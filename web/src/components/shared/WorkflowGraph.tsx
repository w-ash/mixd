import {
  Background,
  ControlButton,
  Controls,
  MiniMap,
  type NodeTypes,
  type OnNodesChange,
  ReactFlow,
  ReactFlowProvider,
  useNodesInitialized,
  useReactFlow,
  useReactFlowStoreApi,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";

import { SmartBezierEdge } from "@jalez/react-flow-smart-edge";
import type { Edge, EdgeTypes, Node } from "@xyflow/react";
import { Maximize2, Minimize2 } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { WorkflowTaskDefSchemaInput } from "#/api/generated/model";
import {
  BaseWorkflowNode,
  type WorkflowNodeData,
} from "#/components/workflow/BaseWorkflowNode";
import { useKeyboardShortcut } from "#/hooks/useKeyboardShortcut";
import type { NodeStatus } from "#/lib/sse-types";
import {
  CANVAS_DOTS,
  FIT_VIEW,
  miniMapNodeColor,
  NODE_CONFIG,
  type NodeCategoryConfig,
} from "#/lib/workflow-config";
import type { DiffStatus } from "#/lib/workflow-diff";
import {
  createInitialNodes,
  layoutWorkflow,
  measuredSizes,
  openingViewport,
} from "#/lib/workflow-layout";

function createNodeComponent(config: NodeCategoryConfig) {
  return ({ data }: { data: WorkflowNodeData }) => (
    <BaseWorkflowNode
      data={data}
      Icon={config.Icon}
      accentColor={config.accentColor}
      label={config.label}
    />
  );
}

const nodeTypes: NodeTypes = Object.fromEntries(
  Object.entries(NODE_CONFIG).map(([category, config]) => [
    category,
    createNodeComponent(config),
  ]),
);

const edgeTypes: EdgeTypes = { smart: SmartBezierEdge };

type LayoutPhase = "measuring" | "layouting" | "done";

const MEASUREMENT_TIMEOUT_MS = 2000;

interface WorkflowGraphProps {
  tasks: WorkflowTaskDefSchemaInput[];
  nodeStatuses?: Map<string, NodeStatus>;
  /** Optional diff highlight map: node ID → diff status for coloring */
  highlightMap?: Map<string, DiffStatus>;
  /**
   * False where the graph already has a dialog of its own. It then opens at a
   * size that can be read, although a long one runs off the side of a phone.
   */
  canExpand?: boolean;
}

export function WorkflowGraph(props: WorkflowGraphProps) {
  return (
    <ReactFlowProvider>
      <WorkflowGraphInner {...props} />
    </ReactFlowProvider>
  );
}

function WorkflowGraphInner({
  tasks,
  nodeStatuses,
  highlightMap,
  canExpand = true,
}: WorkflowGraphProps) {
  const [nodes, setNodes] = useState<Node[]>([]);
  const [edges, setEdges] = useState<Edge[]>([]);
  const [phase, setPhase] = useState<LayoutPhase>("measuring");
  const { getNodes, fitView, setViewport } = useReactFlow();
  const { viewportStore } = useReactFlowStoreApi();
  const nodesInitialized = useNodesInitialized();

  // Track current task set and phase via refs to avoid stale closures
  const tasksRef = useRef(tasks);
  tasksRef.current = tasks;
  const phaseRef = useRef(phase);
  phaseRef.current = phase;

  // Fullscreen toggle
  const [expanded, setExpanded] = useState(false);

  const toggleExpanded = useCallback(() => {
    setExpanded((v) => !v);
    // Re-center after the container resizes from the toggle
    requestAnimationFrame(() => fitView({ ...FIT_VIEW, duration: 200 }));
  }, [fitView]);

  useKeyboardShortcut(["Escape"], toggleExpanded, {
    enabled: expanded,
    inDialogs: true,
  });

  // React Flow reports each node's rendered size as a change. Until the sizes
  // are applied, the nodes never count as initialized.
  const onNodesChange = useCallback<OnNodesChange>(
    (changes) => setNodes((current) => changes.applyTo(current)),
    [],
  );

  // Phase 1: Tasks change → create invisible measurement nodes
  useEffect(() => {
    if (tasks.length === 0) {
      setNodes([]);
      setEdges([]);
      setPhase("done");
      return;
    }
    const { nodes, edges } = createInitialNodes(tasks);
    setNodes(nodes);
    setEdges(edges);
    setPhase("measuring");
  }, [tasks]);

  // Phase 2: Nodes measured → run ELK with real dimensions
  const runLayout = useCallback(
    (useFallback: boolean) => {
      if (phaseRef.current !== "measuring") return;
      setPhase("layouting");

      const dimensions = useFallback ? undefined : measuredSizes(getNodes());

      const currentTasks = tasksRef.current;
      layoutWorkflow(currentTasks, dimensions)
        .then((result) => {
          // Guard against stale results if tasks changed while layouting
          if (tasksRef.current !== currentTasks) return;
          setNodes(result.nodes);
          setEdges(result.edges);
          setPhase("done");
          if (canExpand) fitView({ ...FIT_VIEW, duration: 200 });
          else
            setViewport(
              openingViewport(result.nodes, viewportStore.getState()),
            );
        })
        .catch(() => {
          setPhase("done");
        });
    },
    [getNodes, fitView, setViewport, viewportStore, canExpand],
  );

  // Trigger layout when measurement completes
  useEffect(() => {
    if (phase === "measuring" && nodesInitialized && tasks.length > 0) {
      runLayout(false);
    }
  }, [phase, nodesInitialized, tasks.length, runLayout]);

  // Fallback: if measurement doesn't complete within timeout, use defaults
  useEffect(() => {
    if (phase !== "measuring" || tasks.length === 0) return;
    const timer = setTimeout(() => runLayout(true), MEASUREMENT_TIMEOUT_MS);
    return () => clearTimeout(timer);
  }, [phase, tasks.length, runLayout]);

  // Merge execution status and diff highlights into node data
  const displayNodes = useMemo(() => {
    if (!nodeStatuses?.size && !highlightMap?.size) return nodes;
    return nodes.map((node) => {
      const status = nodeStatuses?.get(node.id);
      const diff = highlightMap?.get(node.id);
      if (!status && !diff) return node;
      return {
        ...node,
        data: {
          ...node.data,
          ...(status && {
            executionStatus: status.status,
            inputTrackCount: status.inputTrackCount,
            outputTrackCount: status.outputTrackCount,
            errorMessage: status.errorMessage,
          }),
          ...(diff && { diffStatus: diff }),
        },
      };
    });
  }, [nodes, nodeStatuses, highlightMap]);

  return (
    // Not `Dialog`: its portal would mount a new canvas on every toggle.
    <div
      {...(expanded && { role: "dialog", "aria-label": "Workflow graph" })}
      className={
        expanded
          ? "fixed inset-0 z-50 h-screen w-screen bg-surface-sunken"
          : "relative h-full w-full"
      }
    >
      {phase !== "done" && (
        <div className="absolute inset-0 z-10 flex items-center justify-center bg-surface-sunken/80">
          <span className="font-display text-sm text-text-muted">
            Computing layout...
          </span>
        </div>
      )}
      <ReactFlow
        nodes={displayNodes}
        edges={edges}
        onNodesChange={onNodesChange}
        nodeTypes={nodeTypes}
        edgeTypes={edgeTypes}
        nodesDraggable={false}
        nodesConnectable={false}
        elementsSelectable={true}
        deleteKeyCode={null}
        fitView
        fitViewOptions={FIT_VIEW}
        minZoom={FIT_VIEW.minZoom}
        proOptions={{ hideAttribution: true }}
      >
        <Controls orientation="horizontal" showInteractive={false}>
          {canExpand && (
            <ControlButton
              onClick={toggleExpanded}
              title={expanded ? "Exit fullscreen" : "Fullscreen"}
            >
              {expanded ? <Minimize2 /> : <Maximize2 />}
            </ControlButton>
          )}
        </Controls>
        {/* Inline, the whole graph is already in view. */}
        {expanded && <MiniMap zoomable pannable nodeColor={miniMapNodeColor} />}
        <Background {...CANVAS_DOTS} />
      </ReactFlow>
    </div>
  );
}

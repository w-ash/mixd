import {
  Background,
  Controls,
  type EdgeTypes,
  MiniMap,
  type Node,
  type NodeTypes,
  ReactFlow,
  useReactFlow,
  useReactFlowStoreApi,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { SmartBezierEdge } from "@jalez/react-flow-smart-edge";
import type { DragEvent } from "react";
import { createContext, use, useCallback, useEffect } from "react";

import {
  BaseWorkflowNode,
  type WorkflowNodeData,
} from "#/components/workflow/BaseWorkflowNode";
import { type NodeSchemas, useNodeSchemas } from "#/hooks/useNodeSchemas";
import {
  CANVAS_DOTS,
  FIT_VIEW,
  fallbackNodeHandles,
  getNodeCategory,
  miniMapNodeColor,
  NODE_CONFIG,
} from "#/lib/workflow-config";
import { openingViewport } from "#/lib/workflow-layout";
import { useEditorStore } from "#/stores/editor-store";

/**
 * One node component serves every category, so React Flow keeps a stable
 * `nodeTypes` map. It reads the schema lookup from context instead of
 * subscribing individually, which keeps the API query to one subscriber.
 */
const NodeSchemasContext = createContext<NodeSchemas | null>(null);

function EditableNode({ data }: { data: WorkflowNodeData }) {
  const schemas = use(NodeSchemasContext);
  const config = getNodeCategory(data.nodeType);
  const handles =
    schemas?.getHandles(data.nodeType) ?? fallbackNodeHandles(data.nodeType);

  return (
    <BaseWorkflowNode
      data={data}
      Icon={config.Icon}
      accentColor={config.accentColor}
      label={config.label}
      configLabels={schemas?.getConfigLabels(data.nodeType)}
      hasInput={handles.input}
      hasOutput={handles.output}
    />
  );
}

const nodeTypes: NodeTypes = Object.fromEntries(
  Object.keys(NODE_CONFIG).map((category) => [category, EditableNode]),
);

const edgeTypes: EdgeTypes = { smart: SmartBezierEdge };

export function EditorCanvas() {
  const schemas = useNodeSchemas();
  const nodes = useEditorStore((s) => s.nodes);
  const edges = useEditorStore((s) => s.edges);
  const onNodesChange = useEditorStore((s) => s.onNodesChange);
  const onEdgesChange = useEditorStore((s) => s.onEdgesChange);
  const onConnect = useEditorStore((s) => s.onConnect);
  const addNode = useEditorStore((s) => s.addNode);
  const selectNode = useEditorStore((s) => s.selectNode);
  const removeSelected = useEditorStore((s) => s.removeSelected);

  const { screenToFlowPosition, setViewport } = useReactFlow();
  const { viewportStore } = useReactFlowStoreApi();

  // Frame a graph that is already loaded, and every layout applied later. A
  // node dropped on a blank canvas leaves the view alone.
  useEffect(() => {
    const frame = (graph: Node[]) => {
      if (graph.length === 0) return;
      setViewport(openingViewport(graph, viewportStore.getState()));
    };
    frame(useEditorStore.getState().nodes);
    return useEditorStore.subscribe((state, previous) => {
      if (state.layoutRevision !== previous.layoutRevision) frame(state.nodes);
    });
  }, [setViewport, viewportStore]);

  const onDragOver = useCallback((event: DragEvent) => {
    event.preventDefault();
    event.dataTransfer.dropEffect = "move";
  }, []);

  const onDrop = useCallback(
    (event: DragEvent) => {
      event.preventDefault();
      const nodeType = event.dataTransfer.getData("application/reactflow");
      if (!nodeType) return;

      const position = screenToFlowPosition({
        x: event.clientX,
        y: event.clientY,
      });
      addNode(nodeType, position);
    },
    [screenToFlowPosition, addNode],
  );

  const onNodeClick = useCallback(
    (_event: React.MouseEvent, node: Node) => {
      selectNode(node.id);
    },
    [selectNode],
  );

  const onPaneClick = useCallback(() => {
    selectNode(null);
  }, [selectNode]);

  return (
    <NodeSchemasContext value={schemas}>
      <ReactFlow
        nodes={nodes}
        edges={edges}
        nodeTypes={nodeTypes}
        edgeTypes={edgeTypes}
        onNodesChange={onNodesChange}
        onEdgesChange={onEdgesChange}
        onConnect={onConnect}
        onDragOver={onDragOver}
        onDrop={onDrop}
        onNodeClick={onNodeClick}
        onPaneClick={onPaneClick}
        nodesDraggable
        nodesConnectable
        elementsSelectable
        deleteKeyCode="Delete"
        onDelete={removeSelected}
        minZoom={FIT_VIEW.minZoom}
        proOptions={{ hideAttribution: true }}
      >
        <Controls showInteractive={false} />
        <MiniMap zoomable pannable nodeColor={miniMapNodeColor} />
        <Background {...CANVAS_DOTS} />
      </ReactFlow>
    </NodeSchemasContext>
  );
}

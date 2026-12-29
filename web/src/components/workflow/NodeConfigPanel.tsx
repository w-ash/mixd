/**
 * Right sidebar panel for editing a selected node's configuration.
 *
 * Reads the selected node from the editor store, fetches its config schema
 * from the API via useNodeSchemas(), and renders a dynamic form with
 * two-way binding via store.updateNodeConfig().
 */

import { Settings2, X } from "lucide-react";
import { useMemo } from "react";

import type {
  ConfigFieldSchema,
  ConnectorMetadataSchema,
} from "#/api/generated/model";
import { NodeTypeBadge } from "#/components/shared/NodeTypeBadge";
import { ServicePlaylistInput } from "#/components/shared/ServicePlaylistInput";
import { IconButton } from "#/components/ui/icon-button";
import { Input } from "#/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "#/components/ui/select";
import { Switch } from "#/components/ui/switch";
import { useAnimatedPresence } from "#/hooks/useAnimatedPresence";
import { useConnectors, useServicesWith } from "#/hooks/useConnectors";
import { useFieldValidation } from "#/hooks/useFieldValidation";
import { useNodeSchemas } from "#/hooks/useNodeSchemas";
import { coerceFieldValue, isFieldVisible } from "#/lib/config-fields";
import { canPushTo } from "#/lib/connectors";
import { formatNodeTypeName, resolveNodeCategory } from "#/lib/workflow-config";
import {
  selectIncomingUpstreams,
  type UpstreamRef,
  useEditorStore,
} from "#/stores/editor-store";

import { MultiSelectInput } from "./fields/MultiSelectInput";
import { TaskRefInput } from "./fields/TaskRefInput";

/** Optional `task_ref` every non-source node declares; only meaningful when
 *  the node has more than one incoming edge to choose between. */
const PRIMARY_INPUT_KEY = "primary_input";

/** The limit of a step that writes where mixd can only add songs. */
const MAX_NEW_SONGS_KEY = "max_new_songs";

/** A step's playlist, on the service that `connector` names. */
const PLAYLIST_KEY = "playlist_id";
const SERVICE_KEY = "connector";

/** The list from which the user picks a step's playlist. */
interface PlaylistSource {
  service: ConnectorMetadataSchema;
  /** The step writes songs to the playlist. */
  onlyAddable: boolean;
}

interface FieldControlProps {
  field: ConfigFieldSchema;
  value: unknown;
  upstreams: readonly UpstreamRef[];
  onChange: (key: string, value: unknown) => void;
  onBlur: (key: string) => void;
  hasError: boolean;
  fieldId: string;
  errorId: string;
  /** Null for a field that isn't a playlist on a signed-in service. */
  playlistSource: PlaylistSource | null;
}

function FieldInput({
  field,
  value,
  playlistSource,
  upstreams,
  onChange,
  onBlur,
  hasError,
  fieldId,
  errorId,
}: FieldControlProps) {
  const ariaProps = {
    "aria-invalid": hasError || undefined,
    "aria-describedby": hasError ? errorId : undefined,
  } as const;
  const errorBorder = hasError ? "border-destructive/50" : "";

  switch (field.field_type) {
    case "string": {
      const textProps = {
        id: fieldId,
        className: `h-8 font-mono text-xs ${errorBorder}`,
        placeholder: field.placeholder ?? undefined,
        value: (value as string) ?? "",
        onBlur: () => onBlur(field.key),
        ...ariaProps,
      };
      return playlistSource ? (
        <ServicePlaylistInput
          {...textProps}
          {...playlistSource}
          onChange={(next) => onChange(field.key, next)}
        />
      ) : (
        <Input
          {...textProps}
          onChange={(e) => onChange(field.key, e.target.value)}
        />
      );
    }

    case "number":
      return (
        <Input
          id={fieldId}
          type="number"
          className={`h-8 font-mono text-xs ${errorBorder}`}
          placeholder={field.placeholder ?? field.default?.toString()}
          min={field.min ?? undefined}
          max={field.max ?? undefined}
          value={value != null ? String(value) : ""}
          onChange={(e) => {
            const num = e.target.value ? Number(e.target.value) : undefined;
            onChange(field.key, num);
          }}
          onBlur={() => onBlur(field.key)}
          {...ariaProps}
        />
      );

    case "select":
      return (
        <Select
          value={
            (value as string) ?? (field.default as string | undefined) ?? ""
          }
          onValueChange={(v) => {
            onChange(field.key, v);
            // Validate immediately on change for selects
            onBlur(field.key);
          }}
        >
          <SelectTrigger
            id={fieldId}
            className={`h-8 w-full font-display text-xs ${errorBorder}`}
            {...ariaProps}
          >
            <SelectValue placeholder="Select..." />
          </SelectTrigger>
          <SelectContent>
            {field.options?.map((opt) => (
              <SelectItem key={opt.value} value={opt.value}>
                <span className="font-display text-xs">{opt.label}</span>
                {opt.description && (
                  <span className="block font-body text-[10px] text-text-faint">
                    {opt.description}
                  </span>
                )}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      );

    case "boolean": {
      const checked = value != null ? Boolean(value) : Boolean(field.default);
      return (
        <div className="flex min-h-[44px] items-center">
          <Switch
            id={fieldId}
            checked={checked}
            onCheckedChange={(c) => onChange(field.key, c)}
          />
        </div>
      );
    }

    case "task_ref":
      return (
        <TaskRefInput
          field={field}
          value={value}
          upstreams={upstreams}
          onChange={onChange}
          onBlur={onBlur}
          hasError={hasError}
          fieldId={fieldId}
          errorId={errorId}
        />
      );

    case "multi_select":
      return (
        <MultiSelectInput
          field={field}
          value={value}
          onChange={onChange}
          onBlur={onBlur}
          hasError={hasError}
          fieldId={fieldId}
          errorId={errorId}
        />
      );
  }
}

function ConfigField({
  error,
  ...control
}: Omit<FieldControlProps, "hasError" | "errorId"> & { error?: string }) {
  const errorId = `${control.fieldId}-error`;
  const hasError = !!error;

  return (
    <>
      <FieldInput {...control} hasError={hasError} errorId={errorId} />
      {hasError && (
        <p
          id={errorId}
          className="animate-fade-up text-[11px] font-body text-destructive"
        >
          {error}
        </p>
      )}
    </>
  );
}

export function NodeConfigPanel() {
  const node = useEditorStore((s) =>
    s.nodes.find((n) => n.id === s.selectedNodeId),
  );
  const selectedNodeId = useEditorStore((s) => s.selectedNodeId);
  const updateNodeConfig = useEditorStore((s) => s.updateNodeConfig);
  const updateNodeTaskId = useEditorStore((s) => s.updateNodeTaskId);
  const selectNode = useEditorStore((s) => s.selectNode);
  const { getSchema, getNodeDescription, getCategory } = useNodeSchemas();
  const { connectors } = useConnectors();
  const { services: withPlaylists } = useServicesWith("playlist_import");

  const isOpen = !!selectedNodeId;
  const { shouldRender, ref, state } = useAnimatedPresence(isOpen);

  const nodeType = node ? (node.data.nodeType as string) : "";
  const fullSchema = getSchema(nodeType);
  const config = (node?.data.config ?? {}) as Record<string, unknown>;
  const service = connectors.find((c) => c.name === config[SERVICE_KEY]);
  const hasSongLimit = service !== undefined && !canPushTo(service);

  // Edges change only on connect/disconnect/rename, never on drag, so the
  // upstream list can read `nodes` non-reactively without going stale.
  const edges = useEditorStore((s) => s.edges);
  const upstreams = useMemo(
    () =>
      selectIncomingUpstreams(
        useEditorStore.getState().nodes,
        edges,
        selectedNodeId,
      ),
    [edges, selectedNodeId],
  );

  // Hidden fields are not validated either: a stale `primary_input` on a
  // single-upstream node would otherwise raise an error nobody can see.
  const schema = useMemo(
    () =>
      fullSchema.filter(
        (f) =>
          (f.key !== PRIMARY_INPUT_KEY || upstreams.length >= 2) &&
          (f.key !== MAX_NEW_SONGS_KEY || hasSongLimit) &&
          isFieldVisible(f, fullSchema, config),
      ),
    [fullSchema, upstreams.length, hasSongLimit, config],
  );

  const validation = useFieldValidation(
    schema,
    config,
    selectedNodeId,
    upstreams,
  );

  if (!shouldRender) return null;

  const animationClass =
    state === "open" ? "animate-slide-in-right" : "animate-slide-out-right";

  // When panel is visible but no node selected (closing animation), show empty
  if (!node) {
    return (
      <div
        ref={ref}
        className={`flex w-80 flex-col border-l border-border bg-surface-sunken ${animationClass}`}
      />
    );
  }

  const taskId = node.data.taskId as string;
  const categoryConfig = resolveNodeCategory(getCategory(nodeType), nodeType);
  const nodeDescription = getNodeDescription(nodeType);
  const playlistSource: PlaylistSource | null =
    service && withPlaylists.includes(service)
      ? { service, onlyAddable: getCategory(nodeType) === "destination" }
      : null;

  const handleFieldChange = (key: string, value: unknown) => {
    const next = { ...config };
    if (value === undefined || value === "") {
      delete next[key];
    } else {
      next[key] = value;
    }
    // The playlist belongs to the previous service.
    if (key === SERVICE_KEY && config[SERVICE_KEY]) delete next[PLAYLIST_KEY];
    // A choice that this one hides must not take effect unseen.
    for (const field of fullSchema) {
      if (!isFieldVisible(field, fullSchema, next)) delete next[field.key];
    }
    updateNodeConfig(node.id, next);
    validation.changeField(key, value);
  };

  const handleFieldBlur = (key: string) => {
    validation.blurField(key);
  };

  const handleTaskIdChange = (newId: string) => {
    const sanitized = newId.replace(/[^a-z0-9_]/g, "");
    if (sanitized && sanitized !== node.id) {
      // Non-reactive read — avoids re-rendering the panel on every node drag
      const currentNodes = useEditorStore.getState().nodes;
      const isDuplicate = currentNodes.some(
        (n) => n.id === sanitized && n.id !== node.id,
      );
      if (!isDuplicate) {
        updateNodeTaskId(node.id, sanitized);
      }
    }
  };

  return (
    <div
      ref={ref}
      className={`flex w-80 flex-col border-l border-border bg-surface-sunken ${animationClass}`}
    >
      {/* Header */}
      <div className="flex items-center justify-between border-b border-border px-4 py-3">
        <div className="flex items-center gap-2">
          <categoryConfig.Icon
            className="size-3.5"
            strokeWidth={1.5}
            style={{ color: categoryConfig.accentColor }}
            aria-hidden="true"
          />
          <NodeTypeBadge nodeType={nodeType} />
        </div>
        <IconButton
          label="Close panel"
          size="icon-xs"
          onClick={() => selectNode(null)}
        >
          <X className="size-3.5" />
        </IconButton>
      </div>

      {/* Form — keyed by node ID for content crossfade */}
      <div
        key={selectedNodeId}
        className="flex-1 animate-fade-up space-y-4 overflow-y-auto p-4"
      >
        {/* Node label */}
        <p className="font-display text-xs font-medium text-text">
          {formatNodeTypeName(nodeType)}
        </p>

        {/* Task ID */}
        <div className="space-y-1.5">
          <label
            htmlFor="config-task-id"
            className="font-display text-[11px] font-medium uppercase tracking-wider text-text-muted"
          >
            Task ID
          </label>
          <Input
            id="config-task-id"
            className="h-8 font-mono text-xs"
            value={taskId}
            onChange={(e) => handleTaskIdChange(e.target.value)}
          />
        </div>

        {/* Dynamic config fields */}
        {schema.length > 0 && (
          <div
            className="h-px w-full"
            style={{
              backgroundColor: `color-mix(in oklch, ${categoryConfig.accentColor} 20%, transparent)`,
            }}
          />
        )}

        {schema.map((field) => {
          const fieldId = `config-${field.key}`;
          return (
            <div key={field.key} className="space-y-1.5">
              <label
                id={`${fieldId}-label`}
                htmlFor={fieldId}
                className="flex items-baseline gap-1 font-display text-[11px] font-medium uppercase tracking-wider text-text-muted"
              >
                {field.label}
                {field.required && (
                  <span className="text-destructive" title="required">
                    *
                  </span>
                )}
              </label>
              {field.description && (
                <p className="font-body text-[10px] text-text-faint">
                  {field.description}
                </p>
              )}
              <ConfigField
                field={field}
                value={coerceFieldValue(field, config[field.key])}
                upstreams={upstreams}
                onChange={handleFieldChange}
                onBlur={handleFieldBlur}
                error={validation.getError(field.key)}
                fieldId={fieldId}
                playlistSource={
                  field.key === PLAYLIST_KEY ? playlistSource : null
                }
              />
            </div>
          );
        })}

        {schema.length === 0 && (
          <div className="flex flex-col items-center gap-3 pt-6 text-center">
            <div className="flex size-10 items-center justify-center rounded-lg bg-surface-elevated">
              <Settings2
                strokeWidth={1.5}
                className="size-[18px] text-text-faint"
              />
            </div>
            <div className="space-y-1">
              <p className="font-display text-xs text-text-muted">
                No configuration needed
              </p>
              {nodeDescription && (
                <p className="max-w-[220px] font-body text-[10px] text-text-faint">
                  {nodeDescription}
                </p>
              )}
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

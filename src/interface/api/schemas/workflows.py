"""Pydantic v2 schemas for workflow API endpoints.

Domain-to-schema conversion functions translate attrs entities into
Pydantic models for JSON serialization.
"""

from datetime import datetime
from typing import cast
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from src.application.workflows.nodes.config_fields import ConfigFieldDef, FieldType
from src.config.constants import NodeType
from src.domain.entities.shared import JsonValue
from src.domain.entities.workflow import (
    RunStatus,
    Workflow,
    WorkflowDef,
    WorkflowRun,
    WorkflowTaskDef,
    WorkflowVersion,
)

# --- Definition schemas (mirror domain entities) ---


class WorkflowTaskDefSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    type: str
    config: dict[str, JsonValue] = {}
    upstream: list[str] = []
    result_key: str | None = None


class WorkflowDefSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    description: str = ""
    version: str = "1.0"
    tasks: list[WorkflowTaskDefSchema] = []


# --- Response schemas ---


class LastRunSchema(BaseModel):
    """Lightweight last-run summary for the workflow list page."""

    id: UUID
    run_number: int
    status: RunStatus
    definition_version: int = 1
    completed_at: datetime | None = None
    output_track_count: int | None = None


class WorkflowSummarySchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    description: str | None = None
    definition_version: int = 1
    task_count: int
    node_types: list[str]
    created_at: datetime | None = None
    updated_at: datetime | None = None
    last_run: LastRunSchema | None = None
    #: Completed runs only — failed/cancelled/crashed attempts are excluded.
    successful_run_count: int = 0


class WorkflowDetailSchema(WorkflowSummarySchema):
    definition: WorkflowDefSchema


class WorkflowTemplateSchema(BaseModel):
    """A built-in template in the gallery — a file-backed definition, not a persisted workflow row."""

    id: str
    name: str
    description: str = ""
    task_count: int
    node_types: list[str]


# --- Request schemas ---


class UseTemplateRequest(BaseModel):
    """Where a template's new playlists go: a service, or only mixd."""

    connector: str | None = None


class CreateWorkflowRequest(BaseModel):
    definition: WorkflowDefSchema


class UpdateWorkflowRequest(BaseModel):
    definition: WorkflowDefSchema


# --- Validation schemas ---


class WorkflowValidationRequest(BaseModel):
    definition: WorkflowDefSchema


class WorkflowValidationErrorSchema(BaseModel):
    task_id: str
    field: str
    message: str
    severity: str | None = None


class WorkflowValidationResponse(BaseModel):
    valid: bool
    errors: list[WorkflowValidationErrorSchema] = []


# --- Node catalog schema ---


class ConfigFieldOptionSchema(BaseModel):
    value: str
    label: str
    description: str | None = None


class ConfigFieldSchema(BaseModel):
    key: str
    label: str
    field_type: FieldType
    required: bool = False
    description: str | None = None
    default: str | float | bool | list[str] | None = None
    placeholder: str | None = None
    min: float | None = None
    max: float | None = None
    options: list[ConfigFieldOptionSchema] = []
    # Show the field only while each of these fields has one of its values, such
    # as ``{"connector": [...]}``. Null shows it always.
    visible_when: dict[str, list[str]] | None = None


class NodeTypeInfoSchema(BaseModel):
    type: str
    category: NodeType
    description: str
    #: Tracklist/playlist shapes the node consumes and produces. A source has no
    #: input; every other category declares both. ``None`` means undeclared.
    input_type: str | None = None
    output_type: str | None = None
    config_fields: list[ConfigFieldSchema] = []
    required_config: list[str] = []
    optional_config: list[str] = []


def config_field_to_schema(field_def: ConfigFieldDef) -> ConfigFieldSchema:
    """Convert an attrs ConfigFieldDef to its Pydantic API schema."""
    return ConfigFieldSchema(
        key=field_def.key,
        label=field_def.label,
        field_type=field_def.field_type,
        required=field_def.required,
        description=field_def.description,
        default=field_def.json_default(),
        placeholder=field_def.placeholder,
        min=field_def.min,
        max=field_def.max,
        options=[
            ConfigFieldOptionSchema(
                value=opt.value,
                label=opt.label,
                description=opt.description,
            )
            for opt in field_def.options
        ],
        visible_when=None
        if field_def.visible_when is None
        else {key: list(values) for key, values in field_def.visible_when.items()},
    )


# --- Run schemas ---


class WorkflowRunNodeSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    node_id: str
    node_type: str
    status: RunStatus
    started_at: datetime | None = None
    completed_at: datetime | None = None
    duration_ms: int = 0
    input_track_count: int | None = None
    output_track_count: int | None = None
    error_message: str | None = None
    execution_order: int = 0
    node_details: dict[str, object] | None = None


class WorkflowRunSummarySchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    workflow_id: UUID
    # Per-workflow sequential number (1-based) — shown to the user instead of the
    # UUID. The UUID `id` stays the addressable key (URLs, SSE, run detail).
    run_number: int
    status: RunStatus
    definition_version: int = 1
    operation_id: str | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    heartbeat_at: datetime | None = None
    duration_ms: int | None = None
    output_track_count: int | None = None
    output_playlist_id: UUID | None = None
    error_message: str | None = None
    created_at: datetime | None = None


class WorkflowRunDetailSchema(WorkflowRunSummarySchema):
    definition_snapshot: WorkflowDefSchema
    output_tracks: list[dict[str, object]] = []
    metric_columns: list[str] = []
    nodes: list[WorkflowRunNodeSchema] = []


class WorkflowRunStartedResponse(BaseModel):
    operation_id: str
    run_id: UUID


# --- Version schemas ---


class WorkflowVersionSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    workflow_id: UUID
    version: int
    definition: WorkflowDefSchema
    created_at: datetime | None = None
    change_summary: str | None = None


class PreviewStartedResponse(BaseModel):
    operation_id: str


# --- Converters ---


def _def_to_schema(wf_def: WorkflowDef) -> WorkflowDefSchema:
    """Convert a domain WorkflowDef to its API schema representation."""
    return WorkflowDefSchema(
        id=wf_def.id,
        name=wf_def.name,
        description=wf_def.description,
        version=wf_def.version,
        tasks=[
            WorkflowTaskDefSchema(
                id=t.id,
                type=t.type,
                config=dict(t.config),
                upstream=t.upstream,
                result_key=t.result_key,
            )
            for t in wf_def.tasks
        ],
    )


def _extract_node_types(wf_def: WorkflowDef) -> list[str]:
    """Extract unique node type categories from workflow tasks."""
    categories: set[str] = set()
    for task in wf_def.tasks:
        if "." in task.type:
            categories.add(task.type.split(".", 1)[0])
        else:
            categories.add(task.type)
    return sorted(categories)


def to_workflow_summary(
    workflow: Workflow,
    last_run: WorkflowRun | None = None,
    successful_run_count: int = 0,
) -> WorkflowSummarySchema:
    last_run_schema: LastRunSchema | None = None
    if last_run is not None:
        last_run_schema = LastRunSchema(
            id=last_run.id,
            run_number=last_run.run_number,
            status=last_run.status,
            definition_version=last_run.definition_version,
            completed_at=last_run.completed_at,
            output_track_count=last_run.output_track_count,
        )
    return WorkflowSummarySchema(
        id=workflow.id,
        name=workflow.definition.name,
        description=workflow.definition.description or None,
        definition_version=workflow.definition_version,
        task_count=len(workflow.definition.tasks),
        node_types=_extract_node_types(workflow.definition),
        created_at=workflow.created_at,
        updated_at=workflow.updated_at,
        last_run=last_run_schema,
        successful_run_count=successful_run_count,
    )


def to_workflow_detail(
    workflow: Workflow,
    last_run: WorkflowRun | None = None,
    successful_run_count: int = 0,
) -> WorkflowDetailSchema:
    summary = to_workflow_summary(
        workflow, last_run=last_run, successful_run_count=successful_run_count
    )
    return WorkflowDetailSchema(
        id=summary.id,
        name=summary.name,
        description=summary.description,
        definition_version=summary.definition_version,
        task_count=summary.task_count,
        node_types=summary.node_types,
        created_at=summary.created_at,
        updated_at=summary.updated_at,
        last_run=summary.last_run,
        successful_run_count=summary.successful_run_count,
        definition=_def_to_schema(workflow.definition),
    )


def to_template_schema(wf_def: WorkflowDef) -> WorkflowTemplateSchema:
    """Convert a built-in WorkflowDef into a lightweight gallery item."""
    return WorkflowTemplateSchema(
        id=wf_def.id,
        name=wf_def.name,
        description=wf_def.description,
        task_count=len(wf_def.tasks),
        node_types=_extract_node_types(wf_def),
    )


def schema_to_workflow_def(schema: WorkflowDefSchema) -> WorkflowDef:
    """Convert a request body schema to a domain WorkflowDef."""
    return WorkflowDef(
        id=schema.id,
        name=schema.name,
        description=schema.description,
        version=schema.version,
        tasks=[
            WorkflowTaskDef(
                id=t.id,
                type=t.type,
                config=dict(t.config),
                upstream=t.upstream,
                result_key=t.result_key,
            )
            for t in schema.tasks
        ],
    )


def to_version_schema(v: WorkflowVersion) -> WorkflowVersionSchema:
    """Convert a domain WorkflowVersion to its API schema."""
    return WorkflowVersionSchema(
        id=v.id,
        workflow_id=v.workflow_id,
        version=v.version,
        definition=_def_to_schema(v.definition),
        created_at=v.created_at,
        change_summary=v.change_summary,
    )


def to_run_summary(run: WorkflowRun) -> WorkflowRunSummarySchema:
    return WorkflowRunSummarySchema(
        id=run.id,
        workflow_id=run.workflow_id,
        run_number=run.run_number,
        status=run.status,
        definition_version=run.definition_version,
        operation_id=run.operation_id,
        started_at=run.started_at,
        completed_at=run.completed_at,
        heartbeat_at=run.heartbeat_at,
        duration_ms=run.duration_ms,
        output_track_count=run.output_track_count,
        output_playlist_id=run.output_playlist_id,
        error_message=run.error_message,
        created_at=run.created_at,
    )


def _extract_metric_columns(output_tracks: list[dict[str, object]]) -> list[str]:
    """Extract metric column names from the first output track's metrics dict."""
    if not output_tracks:
        return []
    metrics = output_tracks[0].get("metrics")
    if isinstance(metrics, dict):
        return sorted(cast("dict[str, object]", metrics))
    return []


def to_run_detail(run: WorkflowRun) -> WorkflowRunDetailSchema:
    summary = to_run_summary(run)
    return WorkflowRunDetailSchema(
        id=summary.id,
        workflow_id=summary.workflow_id,
        run_number=summary.run_number,
        status=summary.status,
        definition_version=summary.definition_version,
        started_at=summary.started_at,
        completed_at=summary.completed_at,
        heartbeat_at=summary.heartbeat_at,
        duration_ms=summary.duration_ms,
        output_track_count=summary.output_track_count,
        output_playlist_id=summary.output_playlist_id,
        error_message=summary.error_message,
        created_at=summary.created_at,
        definition_snapshot=_def_to_schema(run.definition_snapshot),
        output_tracks=run.output_tracks,
        metric_columns=_extract_metric_columns(run.output_tracks),
        nodes=[
            WorkflowRunNodeSchema(
                id=n.id,
                node_id=n.node_id,
                node_type=n.node_type,
                status=n.status,
                started_at=n.started_at,
                completed_at=n.completed_at,
                duration_ms=n.duration_ms,
                input_track_count=n.input_track_count,
                output_track_count=n.output_track_count,
                error_message=n.error_message,
                execution_order=n.execution_order,
                node_details=n.node_details,
            )
            for n in run.nodes
        ],
    )

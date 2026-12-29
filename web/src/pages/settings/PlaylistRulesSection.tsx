import { Info, ListMusic, Plus, X } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router";

import type {
  AssignmentSchema,
  CheckpointStatusSchema,
  ConnectorMetadataSchema,
  OperationStartedResponse,
  SyncTargetSchema,
} from "#/api/generated/model";
import { useListAssignmentsApiV1PlaylistAssignmentsGet } from "#/api/generated/playlist-assignments/playlist-assignments";
import { useRunSyncTargetApiV1SyncTargetsTargetRunPost } from "#/api/generated/sync/sync";
import { ConnectorPlaylistPickerDialog } from "#/components/shared/ConnectorPlaylistPickerDialog";
import { CoverArt } from "#/components/shared/CoverArt";
import { EmptyState } from "#/components/shared/EmptyState";
import { LEAVING_RATING } from "#/components/shared/PlaylistRuleDialog";
import {
  PreferenceBadge,
  type PreferenceState,
} from "#/components/shared/PreferenceToggle";
import { QueryStates } from "#/components/shared/QueryStates";
import { SectionHeader } from "#/components/shared/SectionHeader";
import { ServiceMenu } from "#/components/shared/ServiceMenu";
import { BlocksSkeleton } from "#/components/shared/skeletons";
import { TagChip } from "#/components/shared/TagChip";
import { Button } from "#/components/ui/button";
import { IconButton } from "#/components/ui/icon-button";
import { useServicesWith } from "#/hooks/useConnectors";
import { useImportOperation } from "#/hooks/useImportOperation";
import {
  ruleValueName,
  useRemovePlaylistRule,
} from "#/hooks/useRemovePlaylistRule";
import { getConnectorLabel } from "#/lib/connector-brand";
import { formatCount, formatRelativeTime } from "#/lib/format";
import { pluralize, pluralSuffix } from "#/lib/pluralize";
import { PREFERENCES } from "#/lib/preferences";
import { SYNC_KIND_COPY } from "#/lib/sync-target";
import { OperationCard } from "#/pages/settings/OperationCard";

/** Playlists of one service that give the same thing. */
interface Rule {
  key: string;
  type: AssignmentSchema["action_type"];
  value: string;
  playlists: AssignmentSchema[];
}

/** Ratings from best to worst, then tags by name. */
function groupRules(assignments: AssignmentSchema[]): Rule[] {
  const rules = new Map<string, Rule>();
  for (const assignment of assignments) {
    const { action_type: type, action_value: value } = assignment;
    const key = `${type}:${value}`;
    const rule = rules.get(key) ?? { key, type, value, playlists: [] };
    rule.playlists.push(assignment);
    rules.set(key, rule);
  }
  const rank = ({ type, value }: Rule) =>
    type === "add_tag"
      ? PREFERENCES.length
      : PREFERENCES.findIndex((p) => p.value === value);
  return [...rules.values()].sort(
    (a, b) => rank(a) - rank(b) || a.value.localeCompare(b.value),
  );
}

/** Past this, a rule shows its first playlists and a button for the rest. */
const PLAYLISTS_SHOWN = 4;

function RuleBlock({ rule }: { rule: Rule }) {
  const [showsAll, setShowsAll] = useState(false);
  const { remove, isPending, confirmation } = useRemovePlaylistRule();
  const { type, value, playlists } = rule;
  const songs = playlists.reduce((sum, p) => sum + (p.song_count ?? 0), 0);
  const isLong = playlists.length > PLAYLISTS_SHOWN + 1;
  const shown =
    isLong && !showsAll ? playlists.slice(0, PLAYLISTS_SHOWN) : playlists;
  const name = ruleValueName({ action_type: type, action_value: value });

  const removeFrom = (from: AssignmentSchema[]) =>
    remove({
      action_type: type,
      action_value: value,
      playlists: from.map((p) => ({
        assignmentId: p.id,
        playlistId: p.connector_playlist_id,
        name: p.playlist_name,
        accessible: p.accessible ?? true,
      })),
    });

  return (
    <section
      aria-label={`${name} rule`}
      className="rounded-lg border border-border-muted bg-surface-sunken"
    >
      <div className="flex items-center justify-between gap-3 px-4 py-2">
        <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1">
          {type === "add_tag" ? (
            <TagChip tag={value} className="text-xs" />
          ) : (
            <span className="flex items-center gap-2">
              <PreferenceBadge state={value as PreferenceState} decorative />
              <span className="font-display text-sm font-medium text-text">
                {name}
              </span>
            </span>
          )}
          <span className="font-mono text-xs text-text-muted">
            {pluralize(playlists.length, "playlist")} · {formatCount(songs)}{" "}
            song
            {pluralSuffix(songs)}
          </span>
        </div>
        <Button
          variant="ghost"
          size="sm"
          className="mobile-tap-area -mr-2 text-text-muted"
          aria-label={`Remove the ${name} rule`}
          disabled={isPending}
          onClick={() => removeFrom(playlists)}
        >
          Remove
        </Button>
      </div>
      <ul className="border-t border-border-muted">
        {shown.map((playlist) => (
          <li
            key={playlist.id}
            className="flex items-center gap-3 border-b border-border-muted px-4 py-2 last:border-b-0"
          >
            <CoverArt
              src={playlist.image_url}
              icon={ListMusic}
              className="size-9"
            />
            <div className="min-w-0 flex-1">
              <p
                className="truncate font-display text-sm text-text"
                title={playlist.playlist_name}
              >
                {playlist.playlist_name}
              </p>
              <p className="text-xs text-text-muted">
                {playlist.accessible === false ? (
                  "Not in your account any more"
                ) : (
                  <>
                    <span className="tabular-nums">
                      {formatCount(playlist.song_count ?? 0)}
                    </span>{" "}
                    song{pluralSuffix(playlist.song_count ?? 0)} ·{" "}
                    {playlist.last_run_at
                      ? `ran ${formatRelativeTime(playlist.last_run_at)}`
                      : "hasn't run yet"}
                  </>
                )}
              </p>
            </div>
            {playlists.length > 1 && (
              <IconButton
                label={`Remove ${playlist.playlist_name} from the ${name} rule`}
                size="icon-sm"
                className="text-text-faint"
                disabled={isPending}
                onClick={() => removeFrom([playlist])}
              >
                <X />
              </IconButton>
            )}
          </li>
        ))}
      </ul>
      {isLong && (
        <Button
          variant="ghost"
          size="sm"
          className="mobile-tap-area w-full rounded-t-none border-t border-border-muted text-text-muted"
          aria-expanded={showsAll}
          onClick={() => setShowsAll(!showsAll)}
        >
          {showsAll ? "Show fewer" : `Show all ${playlists.length} playlists`}
        </Button>
      )}
      {confirmation}
    </section>
  );
}

/** One service: its rules, "Run now", and the schedule they share. */
function RulesCard({
  target,
  assignments,
  checkpoint,
  started,
}: {
  target: SyncTargetSchema;
  assignments: AssignmentSchema[];
  checkpoint: CheckpointStatusSchema | undefined;
  /** The sync that a new rule started. */
  started: OperationStartedResponse | undefined;
}) {
  const operation = useImportOperation(
    useRunSyncTargetApiV1SyncTargetsTargetRunPost(),
    target.label,
  );
  const [seen, setSeen] = useState<OperationStartedResponse>();
  if (started && started !== seen) {
    setSeen(started);
    operation.attach(started);
  }
  const copy = SYNC_KIND_COPY.playlist_rules;

  return (
    <OperationCard
      connector={target.service}
      title={target.label}
      description={copy.describe(getConnectorLabel(target.service))}
      checkpoint={checkpoint}
      operationId={operation.operationId}
      runId={operation.runId}
      operationType={`sync:${target.id}`}
      isPending={operation.isPending}
      onTrigger={() => operation.trigger({ target: target.id, data: {} })}
      triggerLabel={copy.action}
      target={target}
    >
      <div className="space-y-3">
        {groupRules(assignments).map((rule) => (
          <RuleBlock key={rule.key} rule={rule} />
        ))}
      </div>
    </OperationCard>
  );
}

/** Ratings and tags that a playlist gives to the songs in it. */
export function PlaylistRulesSection({
  targets,
  checkpoints,
}: {
  targets: SyncTargetSchema[];
  checkpoints: CheckpointStatusSchema[];
}) {
  const { data, isPending, isLoadingError, error } =
    useListAssignmentsApiV1PlaylistAssignmentsGet();
  const assignments = data?.status === 200 ? data.data.data : [];
  const { services } = useServicesWith("playlist_import");
  const [picking, setPicking] = useState<ConnectorMetadataSchema | null>(null);
  const [started, setStarted] = useState<
    Record<string, OperationStartedResponse>
  >({});

  const ruleTargets = targets.filter(
    (target) =>
      target.kind === "playlist_rules" &&
      assignments.some((a) => a.connector_name === target.service),
  );
  const isEmpty = assignments.length === 0;
  const addButton = (
    <ServiceMenu
      services={services}
      describe={(service) => `${service} playlists`}
      onPick={setPicking}
    >
      <Button size="sm" variant={isEmpty ? "default" : "outline"}>
        <Plus className="size-3.5" aria-hidden="true" />
        Add a rule
      </Button>
    </ServiceMenu>
  );

  return (
    <section className="space-y-3" aria-label="Playlist rules">
      <div className="flex items-end justify-between gap-3">
        <SectionHeader
          title="Playlist Rules"
          description="Playlists that mean something: each song you put in one gets its rating or tag here."
        />
        {!isEmpty && services.length > 0 && addButton}
      </div>

      <QueryStates
        loading={isPending}
        isError={isLoadingError}
        error={error}
        errorHeading="Couldn't load your playlist rules"
        skeleton={<BlocksSkeleton count={1} className="h-32 rounded-xl" />}
        isEmpty={isEmpty}
        empty={
          <EmptyState
            icon={<ListMusic className="size-8" />}
            heading="No playlist rules yet"
            description={
              services.length > 0
                ? "Choose the playlists that hold your best songs, say Star, and each song you add to them is a Star in mixd."
                : "Connect a service with playlists, then let a playlist rate or tag the songs in it."
            }
            action={
              services.length > 0 ? (
                addButton
              ) : (
                <Button size="sm" asChild>
                  <Link to="/settings/integrations">Connect a service</Link>
                </Button>
              )
            }
          />
        }
      >
        {ruleTargets.map((target) => (
          <RulesCard
            key={target.id}
            target={target}
            assignments={assignments.filter(
              (a) => a.connector_name === target.service,
            )}
            checkpoint={checkpoints.find((c) => c.target === target.id)}
            started={started[target.service]}
          />
        ))}
        <p className="flex gap-2 text-sm text-text-muted">
          <Info className="mt-0.5 size-4 shrink-0" aria-hidden="true" />
          <span>
            {LEAVING_RATING} Its tag goes, unless another rule gives it too. To
            empty a playlist and keep what it gave, remove the rule first.
          </span>
        </p>
      </QueryStates>

      {picking && (
        <ConnectorPlaylistPickerDialog
          open
          mode="rule"
          connector={picking}
          onOpenChange={(open) => !open && setPicking(null)}
          onRuleCreated={(operation) =>
            operation && setStarted({ ...started, [picking.name]: operation })
          }
        />
      )}
    </section>
  );
}

import { AlertTriangle, Info, ListMusic, Plus, X } from "lucide-react";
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
import { ConnectorPlaylistPickerDialog } from "#/components/shared/ConnectorPlaylistPickerDialog";
import { CoverArt } from "#/components/shared/CoverArt";
import { EmptyState } from "#/components/shared/EmptyState";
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
import {
  ruleValueName,
  useRemovePlaylistRule,
} from "#/hooks/useRemovePlaylistRule";
import { getConnectorLabel } from "#/lib/connector-brand";
import { formatCount, formatDate, formatRelativeTime } from "#/lib/format";
import { pluralize, pluralSuffix } from "#/lib/pluralize";
import {
  describeRatingRule,
  PREFERENCES,
  parsePreference,
  preferenceRank,
} from "#/lib/preferences";
import { OperationCard } from "#/pages/settings/OperationCard";
import { useSyncPanel } from "#/pages/settings/useSyncPanel";

/** Playlists of one service that give the same thing. */
interface Rule extends Pick<AssignmentSchema, "action_type" | "action_value"> {
  key: string;
  playlists: AssignmentSchema[];
}

/** Ratings from best to worst, then tags by name. */
function groupRules(assignments: AssignmentSchema[]): Rule[] {
  const rules = new Map<string, Rule>();
  for (const assignment of assignments) {
    const { action_type, action_value } = assignment;
    const key = `${action_type}:${action_value}`;
    const rule = rules.get(key) ?? {
      key,
      action_type,
      action_value,
      playlists: [],
    };
    rule.playlists.push(assignment);
    rules.set(key, rule);
  }
  const rank = ({ action_type, action_value }: Rule) =>
    action_type === "add_tag"
      ? PREFERENCES.length
      : preferenceRank(action_value);
  return [...rules.values()].sort(
    (a, b) => rank(a) - rank(b) || a.action_value.localeCompare(b.action_value),
  );
}

/** Past this, a rule shows its first playlists and a button for the rest. */
const PLAYLISTS_SHOWN = 4;

/** How the rule does on one playlist, or what keeps it from running. */
function PlaylistStatus({ playlist }: { playlist: AssignmentSchema }) {
  const { accessible, connector_name, last_run_at, unreadable_since } =
    playlist;
  const songs = playlist.song_count ?? 0;
  if (accessible === false) {
    return (
      <p className="text-xs text-text-muted">Not in your account any more</p>
    );
  }
  if (unreadable_since) {
    return (
      <p className="flex items-start gap-1.5 text-xs text-status-expired">
        <AlertTriangle className="mt-0.5 size-3 shrink-0" aria-hidden="true" />
        <span>
          {`No songs from ${getConnectorLabel(connector_name)} since ${formatDate(unreadable_since)}. The playlist is deleted or empty.`}
        </span>
      </p>
    );
  }
  return (
    <p className="text-xs text-text-muted">
      <span className="tabular-nums">{formatCount(songs)}</span> song
      {pluralSuffix(songs)} so far ·{" "}
      {last_run_at
        ? `ran ${formatRelativeTime(last_run_at)}`
        : "hasn't run yet"}
    </p>
  );
}

function RuleBlock({ rule }: { rule: Rule }) {
  const [showsAll, setShowsAll] = useState(false);
  const { remove, isPending } = useRemovePlaylistRule();
  const { action_type, action_value, playlists } = rule;
  const songs = playlists.reduce((sum, p) => sum + (p.song_count ?? 0), 0);
  const isLong = playlists.length > PLAYLISTS_SHOWN + 1;
  const shown =
    isLong && !showsAll ? playlists.slice(0, PLAYLISTS_SHOWN) : playlists;
  const rating =
    action_type === "add_tag" ? null : parsePreference(action_value);
  const name = ruleValueName(rule);

  const removeFrom = (from: AssignmentSchema[]) =>
    remove({
      ...rule,
      playlists: from.map((p) => ({
        assignmentId: p.id,
        name: p.playlist_name,
      })),
    });

  return (
    <section
      aria-label={`${name} rule`}
      className="rounded-lg border border-border-muted bg-surface-sunken"
    >
      <div className="flex items-center justify-between gap-3 px-4 py-2">
        <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1">
          {action_type === "add_tag" ? (
            <TagChip tag={action_value} className="text-xs" />
          ) : (
            <span className="flex items-center gap-2">
              <PreferenceBadge
                state={action_value as PreferenceState}
                decorative
              />
              <span className="font-display text-sm font-medium text-text">
                {name}
              </span>
            </span>
          )}
          <span className="font-mono text-xs text-text-muted">
            {pluralize(playlists.length, "playlist")} · {formatCount(songs)}{" "}
            song
            {pluralSuffix(songs)} so far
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
      {rating && (
        <p className="px-4 pb-3 text-xs text-text-muted">
          {describeRatingRule(rating)}
        </p>
      )}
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
              <PlaylistStatus playlist={playlist} />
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
  const { operation, panel } = useSyncPanel(target, checkpoint);
  const [seen, setSeen] = useState<OperationStartedResponse>();
  if (started && started !== seen) {
    setSeen(started);
    operation.attach(started);
  }

  return (
    <OperationCard
      {...panel}
      title={target.label}
      onTrigger={() => operation.trigger({ target: target.id, data: {} })}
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
            A song that you take out of a playlist keeps its rating and tags.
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

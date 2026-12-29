import { useState } from "react";

import type {
  AssignmentActionType,
  ConnectorMetadataSchema,
  ConnectorPlaylistBrowseSchema,
  OperationStartedResponse,
} from "#/api/generated/model";
import { useCreateAssignmentsApiV1PlaylistAssignmentsPost } from "#/api/generated/playlist-assignments/playlist-assignments";
import { Button } from "#/components/ui/button";
import {
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "#/components/ui/dialog";
import { ExplainedButton } from "#/components/ui/explained-button";
import { ResponsiveDialog } from "#/components/ui/responsive-dialog";
import { SegmentedControl } from "#/components/ui/segmented-control";
import { pluralize } from "#/lib/pluralize";
import { PREFERENCES, parsePreference } from "#/lib/preferences";
import { toasts } from "#/lib/toasts";

import { type PreferenceState, PreferenceToggle } from "./PreferenceToggle";
import { TagAutocomplete } from "./TagAutocomplete";
import { TagChip } from "./TagChip";

const GIVES = [
  { value: "set_preference", label: "A rating" },
  { value: "add_tag", label: "A tag" },
] as const satisfies { value: AssignmentActionType; label: string }[];

/** What becomes of a rating that a rule gave, when its song leaves the playlist. */
export const LEAVING_RATING =
  "A song that leaves the playlist loses the rule's rating. It falls back to the rating of another rule, to the one you gave it before, or to Yah if you like it on a service.";

interface PlaylistRuleDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  connector: ConnectorMetadataSchema;
  /** The playlists that get the rule. All of them belong to the connector. */
  playlists: readonly Pick<
    ConnectorPlaylistBrowseSchema,
    "connector_playlist_db_id" | "name" | "current_assignments"
  >[];
  /** Gets the sync that applies the new rule, or null if a sync runs already and
   * the next one applies it. */
  onCreated?: (started: OperationStartedResponse | null) => void;
}

/** Asks what the songs of the playlists get, and makes the rule. */
export function PlaylistRuleDialog({
  open,
  onOpenChange,
  connector,
  playlists,
  onCreated,
}: PlaylistRuleDialogProps) {
  const ratingOf = ({ current_assignments }: (typeof playlists)[number]) =>
    current_assignments.find((a) => a.action_type === "set_preference")
      ?.action_value;
  const only = playlists.length === 1 ? playlists[0] : undefined;

  const [gives, setGives] = useState<AssignmentActionType>("set_preference");
  const [rating, setRating] = useState<PreferenceState | null>(
    parsePreference((only && ratingOf(only)) ?? null),
  );
  const [tag, setTag] = useState<string | null>(null);
  const value = gives === "add_tag" ? tag : rating;

  // A playlist has one rating rule, so a new one takes the place of the old.
  const replaced =
    gives === "set_preference" && rating !== null
      ? playlists.filter((p) => (ratingOf(p) ?? rating) !== rating)
      : [];
  const isTag = gives === "add_tag";
  const isNew = playlists.some(
    ({ current_assignments }) =>
      !current_assignments.some(
        (a) => a.action_type === gives && a.action_value === value,
      ),
  );

  const create = useCreateAssignmentsApiV1PlaylistAssignmentsPost({
    mutation: {
      onSuccess: (response) => {
        if (response.status !== 202) return;
        const { operation } = response.data;
        toasts.success("Rule added", {
          description: operation
            ? `mixd is ${isTag ? "tagging" : "rating"} the songs now.`
            : `Your rules are running already. The next run ${isTag ? "tags" : "rates"} these songs.`,
        });
        onCreated?.(operation);
        onOpenChange(false);
      },
      // The toast speaks of the rule, so the lists must be current first.
      meta: {
        errorLabel: "Couldn't add the rule",
        invalidates: ["playlist-assignments", "operation-runs"],
        awaitInvalidation: true,
      },
    },
  });

  const cantAdd =
    value === null
      ? `Choose a ${isTag ? "tag" : "rating"} first.`
      : isNew
        ? undefined
        : `The ${only ? "playlist already has" : "playlists already have"} this rule.`;
  const meaning = PREFERENCES.find((p) => p.value === rating);

  return (
    <ResponsiveDialog
      open={open}
      onOpenChange={onOpenChange}
      className="sm:max-w-md"
    >
      <DialogHeader>
        <DialogTitle>
          {only
            ? `Rule for '${only.name}'`
            : `Rule for ${pluralize(playlists.length, "playlist")}`}
        </DialogTitle>
        <DialogDescription>
          The songs in {only ? "this playlist" : "these playlists"} get it now,
          and so does each song that you add on {connector.display_name} later.
          What you change in mixd after that stays.
          {!isTag && " A rule never lowers a rating that a song already has."}
        </DialogDescription>
      </DialogHeader>

      <div className="space-y-4">
        <SegmentedControl
          label="What the songs get"
          options={GIVES}
          value={gives}
          onValueChange={setGives}
          className="flex w-full"
        />
        {isTag ? (
          <div className="min-h-24">
            {tag === null ? (
              <TagAutocomplete
                autoFocus
                onAdd={(raw) => setTag(raw.trim())}
                placeholder="Type a tag (e.g. mood:chill)"
              />
            ) : (
              <TagChip tag={tag} onRemove={() => setTag(null)} />
            )}
          </div>
        ) : (
          <div className="flex min-h-24 flex-col items-center gap-2">
            <PreferenceToggle value={rating} onChange={setRating} />
            <p aria-live="polite" className="text-sm text-text-muted">
              {meaning ? (
                <>
                  <span className="font-display text-text">{meaning.name}</span>
                  : {meaning.meaning}
                </>
              ) : (
                "Choose a rating"
              )}
            </p>
            {replaced.length > 0 && (
              <p className="text-center text-sm text-text-muted">
                {only
                  ? "It takes the place of the rating rule that the playlist has."
                  : `${pluralize(replaced.length, "playlist")} already ${replaced.length === 1 ? "has" : "have"} another rating rule. This one takes its place.`}
              </p>
            )}
          </div>
        )}
        <p className="text-xs text-text-muted">
          {isTag
            ? "A song that leaves the playlist loses the tag, unless another rule gives it too."
            : LEAVING_RATING}
        </p>
      </div>

      <DialogFooter>
        <Button
          variant="ghost"
          onClick={() => onOpenChange(false)}
          disabled={create.isPending}
        >
          Cancel
        </Button>
        <ExplainedButton
          disabledReason={cantAdd}
          disabled={create.isPending}
          onClick={() => {
            if (value === null) return;
            create.mutate({
              data: {
                connector_playlist_ids: playlists.map(
                  (p) => p.connector_playlist_db_id,
                ),
                action_type: gives,
                action_value: value,
              },
            });
          }}
        >
          Add rule
        </ExplainedButton>
      </DialogFooter>
    </ResponsiveDialog>
  );
}

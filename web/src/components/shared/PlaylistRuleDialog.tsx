import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import type {
  AssignmentActionType,
  AssignmentPreviewResponse,
  ConnectorMetadataSchema,
  ConnectorPlaylistBrowseSchema,
  OperationStartedResponse,
  ReplacedRatings,
  RuleSync,
} from "#/api/generated/model";
import {
  getPreviewAssignmentsApiV1PlaylistAssignmentsPreviewPostUrl,
  previewAssignmentsApiV1PlaylistAssignmentsPreviewPost,
  useCreateAssignmentsApiV1PlaylistAssignmentsPost,
} from "#/api/generated/playlist-assignments/playlist-assignments";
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
import {
  describeRatingRule,
  PREFERENCES,
  parsePreference,
  preferenceName,
  preferenceRank,
} from "#/lib/preferences";
import { toasts } from "#/lib/toasts";

import { type PreferenceState, PreferenceToggle } from "./PreferenceToggle";
import { TagAutocomplete } from "./TagAutocomplete";
import { TagChip } from "./TagChip";

const GIVES = [
  { value: "set_preference", label: "A rating" },
  { value: "add_tag", label: "A tag" },
] as const satisfies { value: AssignmentActionType; label: string }[];

/** What rates or tags the songs that are in the playlists already. */
function describeSync(sync: RuleSync, isTag: boolean) {
  switch (sync) {
    case "started":
      return `mixd is ${isTag ? "tagging" : "rating"} the songs now.`;
    case "running":
      return `Your rules are running already. The next run ${isTag ? "tags" : "rates"} these songs.`;
    case "not_started":
      return `The run couldn't start. Press Run now in Settings → Sync to ${isTag ? "tag" : "rate"} these songs.`;
  }
}

/** The rules that a new rating rule replaces, and how many songs they rated. */
function useReplacedRules(playlistIds: string[], rating: string | null) {
  const body = { connector_playlist_ids: playlistIds, action_value: rating };
  const { data, isFetching, isError, refetch } = useQuery({
    queryKey: [
      getPreviewAssignmentsApiV1PlaylistAssignmentsPreviewPostUrl(),
      body,
    ],
    queryFn: () =>
      previewAssignmentsApiV1PlaylistAssignmentsPreviewPost({
        ...body,
        action_value: rating ?? "",
      }),
    enabled: rating !== null,
    // The answer decides what happens to ratings, so an old one won't do.
    staleTime: 0,
    refetchOnWindowFocus: false,
  });
  return {
    preview: !isFetching && data?.status === 200 ? data.data : undefined,
    failed: isError && !isFetching,
    refetch,
  };
}

/** Asks what happens to the songs that still have the rating of a replaced rule. */
function ReplacedRatingsField({
  preview: { replaces, song_count },
  rating,
  value,
  onValueChange,
}: {
  preview: AssignmentPreviewResponse;
  rating: PreferenceState;
  /** Undefined until the user chooses. */
  value: ReplacedRatings | undefined;
  onValueChange: (value: ReplacedRatings) => void;
}) {
  const isOne = song_count === 1;
  const old = new Set(replaces.map((r) => r.action_value));
  const oldName =
    old.size === 1 ? preferenceName(replaces[0].action_value) : null;
  const isLower = replaces.some(
    (r) => preferenceRank(r.action_value) < preferenceRank(rating),
  );
  const question = `${pluralize(song_count, "song")} still ${isOne ? "has" : "have"} the ${oldName ?? "rating"} that ${replaces.length === 1 ? "it" : "they"} gave ${isOne ? "it" : "them"}. What happens to ${isOne ? "it" : "them"}?`;

  return (
    <div className="space-y-3 rounded-lg border border-border-muted bg-surface-sunken p-4">
      <p className="text-sm text-text-muted">
        {replaces.length === 1
          ? `'${replaces[0].playlist_name}' has a ${preferenceName(replaces[0].action_value)} rule. This one takes its place.`
          : `${pluralize(replaces.length, "playlist")} have another rating rule. This one takes its place.`}
      </p>
      {song_count > 0 && (
        <>
          <p className="text-sm text-text">{question}</p>
          <SegmentedControl
            label={question}
            options={[
              { value: "change", label: `Change to ${preferenceName(rating)}` },
              {
                value: "keep",
                label: oldName
                  ? `Keep as ${oldName}`
                  : `Keep as ${isOne ? "it is" : "they are"}`,
              },
            ]}
            value={value}
            onValueChange={onValueChange}
            className="flex w-full"
          />
          <p className="text-xs text-text-muted">
            Songs that you rated yourself stay as they are.
            {isLower && " The change takes no like back on a service."}
          </p>
        </>
      )}
    </div>
  );
}

interface PlaylistRuleDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  connector: ConnectorMetadataSchema;
  /** The playlists that get the rule. All of them belong to the connector. */
  playlists: readonly Pick<
    ConnectorPlaylistBrowseSchema,
    "connector_playlist_db_id" | "name" | "current_assignments"
  >[];
  /** Gets the sync that applies the new rule, or null if none was started. */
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
  const only = playlists.length === 1 ? playlists[0] : undefined;

  const [gives, setGives] = useState<AssignmentActionType>("set_preference");
  const [rating, setRating] = useState<PreferenceState | null>(
    parsePreference(
      only?.current_assignments.find((a) => a.action_type === "set_preference")
        ?.action_value ?? null,
    ),
  );
  const [replaced, setReplaced] = useState<ReplacedRatings>();
  const [tag, setTag] = useState<string | null>(null);
  const value = gives === "add_tag" ? tag : rating;

  const isTag = gives === "add_tag";
  const isNew = playlists.some(
    ({ current_assignments }) =>
      !current_assignments.some(
        (a) => a.action_type === gives && a.action_value === value,
      ),
  );

  // A playlist has one rating rule, so a new one takes the place of the old.
  const { preview, failed, refetch } = useReplacedRules(
    playlists.map((p) => p.connector_playlist_db_id),
    !isTag && isNew ? rating : null,
  );
  const replacedCount = preview?.replaces.length ?? 0;
  const isAsking = !!preview && preview.song_count > 0;

  // The songs that a replaced rule handled aren't new to the rule that takes its place.
  const firstRuleCount = playlists.length - replacedCount;
  const these = only ? "this playlist" : "these playlists";
  const others =
    firstRuleCount === 1
      ? "the other playlist"
      : `the other ${firstRuleCount} playlists`;
  const which = replacedCount > 0 ? others : these;
  const describeSongs = () => {
    const added = `Each song that you add on ${connector.display_name}`;
    // Until the server has said what is replaced, only this is sure.
    if (!isTag && !preview) return `${added} gets it.`;
    return firstRuleCount === 0
      ? `${added} from now on gets it.`
      : `The songs in ${which} get it now, and so does each song that you add on ${connector.display_name} later.`;
  };

  const create = useCreateAssignmentsApiV1PlaylistAssignmentsPost({
    mutation: {
      onSuccess: (response) => {
        if (response.status !== 202) return;
        const { operation, sync, changed_count = 0 } = response.data;
        toasts.success("Rule added", {
          description: [
            changed_count > 0 &&
              rating &&
              `Changed ${pluralize(changed_count, "song")} to ${preferenceName(rating)}.`,
            describeSync(sync, isTag),
          ]
            .filter(Boolean)
            .join(" "),
        });
        onCreated?.(operation);
        onOpenChange(false);
      },
      // The playlist can have got another rule since the question.
      onError: () => {
        if (!isTag) void refetch();
      },
      // The toast speaks of the rule, so the lists must be current first.
      meta: {
        errorLabel: "Couldn't add the rule",
        invalidates: ["playlist-assignments", "operation-runs", "tracks"],
        awaitInvalidation: true,
      },
    },
  });

  const whyNot = () => {
    if (value === null) return `Choose a ${isTag ? "tag" : "rating"} first.`;
    if (!isNew) {
      return `The ${only ? "playlist already has" : "playlists already have"} this rule.`;
    }
    if (isTag) return undefined;
    if (failed) return "Couldn't check which rule this one replaces.";
    if (!preview) return "Checking which rule this one replaces…";
    if (isAsking && replaced === undefined) {
      return `Choose what happens to the ${pluralize(preview.song_count, "song")} first.`;
    }
    return undefined;
  };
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
        {/* The height of the longest text, so that no answer moves what is below. */}
        <DialogDescription className="min-h-15">
          {describeSongs()} What you change in mixd after that stays.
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
            <PreferenceToggle
              value={rating}
              onChange={(next) => {
                setRating(next);
                // The answer was about the other rating.
                setReplaced(undefined);
              }}
            />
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
            {rating && (
              <p className="text-center text-sm text-text-muted">
                {describeRatingRule(rating)}
              </p>
            )}
          </div>
        )}
        {preview && replacedCount > 0 && rating && (
          <ReplacedRatingsField
            preview={preview}
            rating={rating}
            value={replaced}
            onValueChange={setReplaced}
          />
        )}
        {failed && (
          <div
            role="alert"
            className="flex items-center justify-between gap-3 text-sm text-status-expired"
          >
            Couldn't check which rule this one replaces.
            <Button variant="outline" size="sm" onClick={() => refetch()}>
              Try again
            </Button>
          </div>
        )}
        <p className="text-xs text-text-muted">
          A song that you take out of the playlist keeps its{" "}
          {isTag ? "tag" : "rating"}.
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
          disabledReason={whyNot()}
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
                ...(isAsking && { replaced_ratings: replaced }),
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

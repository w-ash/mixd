import { useMutation, useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useState } from "react";

import { invalidateTags } from "#/api/cache-tags";
import { ApiError } from "#/api/client";
import type {
  AssignmentActionType,
  CreateAssignmentsRequest,
} from "#/api/generated/model";
import {
  createAssignmentsApiV1PlaylistAssignmentsPost,
  deleteAssignmentApiV1PlaylistAssignmentsAssignmentIdDelete,
} from "#/api/generated/playlist-assignments/playlist-assignments";
import { ConfirmationDialog } from "#/components/shared/ConfirmationDialog";
import { useUndoToast } from "#/hooks/useUndoToast";
import { pluralize } from "#/lib/pluralize";
import { preferenceName } from "#/lib/preferences";
import { toasts } from "#/lib/toasts";

interface RulePlaylist {
  assignmentId: string;
  playlistId: string;
  name: string;
  /** False: not in the user's account, so the rule can't be made again. */
  accessible: boolean;
}

export interface PlaylistRule {
  action_type: AssignmentActionType;
  action_value: string;
  playlists: RulePlaylist[];
}

/** What the rule gives, in the user's words: "Star" or "mood:chill". */
export function ruleValueName({
  action_type,
  action_value,
}: Pick<PlaylistRule, "action_type" | "action_value">): string {
  return action_type === "set_preference"
    ? preferenceName(action_value)
    : action_value;
}

/** "'Best'" or "3 playlists". */
const nameOf = (playlists: RulePlaylist[]) =>
  playlists.length === 1
    ? `'${playlists[0].name}'`
    : pluralize(playlists.length, "playlist");

/** Follows the name of the playlists: "is no longer in your account". */
const areGone = (playlists: RulePlaylist[]) =>
  `${playlists.length === 1 ? "is" : "are"} no longer in your account`;

const keeps = ({ action_type }: PlaylistRule) =>
  `The songs keep their ${action_type === "add_tag" ? "tag" : "rating"}.`;

const isGone = (error: unknown) =>
  error instanceof ApiError && error.status === 404;

interface RemovePlaylistRule {
  /** Removes the rule from its playlists. Asks first if it can't be made again. */
  remove: (rule: PlaylistRule) => void;
  isPending: boolean;
  /** The question. Render it where it outlives the button. */
  confirmation: ReactNode;
}

/** Removes a rule from all of its playlists, and offers to take that back. */
export function useRemovePlaylistRule(): RemovePlaylistRule {
  const queryClient = useQueryClient();
  const undoToast = useUndoToast();
  const [asked, setAsked] = useState<PlaylistRule | null>(null);
  const write = {
    invalidates: ["playlist-assignments", "operation-runs"],
    awaitInvalidation: true,
  } as const;
  const restore = useMutation({
    mutationFn: (rule: CreateAssignmentsRequest) =>
      createAssignmentsApiV1PlaylistAssignmentsPost(rule),
    meta: { ...write, suppressErrorToast: true },
  });

  const remove = useMutation({
    /** Returns the playlists that still have the rule, after every answer is in. */
    mutationFn: async ({ playlists }: PlaylistRule) => {
      const results = await Promise.allSettled(
        playlists.map(({ assignmentId }) =>
          deleteAssignmentApiV1PlaylistAssignmentsAssignmentIdDelete(
            assignmentId,
          ),
        ),
      );
      const errors = results.map((result) =>
        result.status === "rejected" && !isGone(result.reason)
          ? result.reason
          : null,
      );
      if (errors.every((error) => error !== null)) throw errors[0];
      return playlists.filter((_, index) => errors[index] !== null);
    },
    onSuccess: (failed, rule) => {
      const { action_type, action_value } = rule;
      const removed = rule.playlists.filter((p) => !failed.includes(p));
      const lost = removed.filter((p) => !p.accessible);
      const connector_playlist_ids = removed
        .filter((p) => p.accessible)
        .map((p) => p.playlistId);

      const message = `Removed the ${ruleValueName(rule)} rule from ${nameOf(removed)}`;
      const description = [
        failed.length > 0 &&
          `Couldn't remove it from ${failed.map((p) => `'${p.name}'`).join(", ")}.`,
        keeps(rule),
      ]
        .filter(Boolean)
        .join(" ");
      if (connector_playlist_ids.length === 0) {
        toasts.success(message, { description });
        return;
      }
      undoToast.show({
        message,
        description,
        undo: () =>
          restore.mutateAsync({
            connector_playlist_ids,
            action_type,
            action_value,
            // The songs kept what the rule gave them, and the user can have
            // changed some of them since.
            only_songs_added_later: true,
          }),
        undoneDescription:
          lost.length > 0
            ? `Not for ${nameOf(lost)}, because ${lost.length === 1 ? "it" : "they"} ${areGone(lost)}.`
            : undefined,
      });
    },
    // The rule can be gone, changed by another tab.
    onError: () => invalidateTags(queryClient, write.invalidates),
    // The toast names the rule, so the lists must be current first.
    meta: { ...write, errorLabel: "Couldn't remove the rule" },
  });

  const lost = asked?.playlists.filter((p) => !p.accessible) ?? [];
  return {
    remove: (rule) =>
      rule.playlists.every((p) => p.accessible)
        ? remove.mutate(rule)
        : setAsked(rule),
    isPending: remove.isPending,
    confirmation: asked && (
      <ConfirmationDialog
        open
        onOpenChange={() => setAsked(null)}
        title={`Remove the ${ruleValueName(asked)} rule from ${nameOf(asked.playlists)}`}
        description={`${nameOf(lost)} ${areGone(lost)}, so you can't make ${asked.playlists.length === lost.length ? "this rule" : "that part of the rule"} again. ${keeps(asked)}`}
        confirmLabel="Remove rule"
        destructive
        onConfirm={() => {
          remove.mutate(asked);
          setAsked(null);
        }}
      />
    ),
  };
}

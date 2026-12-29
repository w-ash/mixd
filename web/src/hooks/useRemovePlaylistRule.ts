import { useMutation, useQueryClient } from "@tanstack/react-query";

import { invalidateTags } from "#/api/cache-tags";
import type { AssignmentActionType } from "#/api/generated/model";
import type { CreateAssignmentsRequest } from "#/api/generated/model/createAssignmentsRequest";
import {
  createAssignmentsApiV1PlaylistAssignmentsPost,
  deleteAssignmentApiV1PlaylistAssignmentsAssignmentIdDelete,
} from "#/api/generated/playlist-assignments/playlist-assignments";
import { useUndoToast } from "#/hooks/useUndoToast";
import { pluralize } from "#/lib/pluralize";
import { preferenceName } from "#/lib/preferences";
import { toasts } from "#/lib/toasts";

export interface PlaylistRule {
  action_type: AssignmentActionType;
  action_value: string;
  playlists: {
    assignmentId: string;
    playlistId: string;
    name: string;
    /** False: not in the user's account, so the rule can't be made again. */
    accessible: boolean;
  }[];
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

/** Removes a rule from all of its playlists, and offers to take that back. */
export function useRemovePlaylistRule() {
  const queryClient = useQueryClient();
  const undoToast = useUndoToast();
  const write = {
    invalidates: ["playlist-assignments", "operation-runs"],
    awaitInvalidation: true,
  } as const;
  const restore = useMutation({
    mutationFn: (rule: CreateAssignmentsRequest) =>
      createAssignmentsApiV1PlaylistAssignmentsPost(rule),
    meta: { ...write, suppressErrorToast: true },
  });

  return useMutation({
    mutationFn: async ({ playlists }: PlaylistRule) => {
      await Promise.all(
        playlists.map(({ assignmentId }) =>
          deleteAssignmentApiV1PlaylistAssignmentsAssignmentIdDelete(
            assignmentId,
          ),
        ),
      );
    },
    onSuccess: (_, rule) => {
      const { action_type, action_value, playlists } = rule;
      const where =
        playlists.length === 1
          ? `'${playlists[0].name}'`
          : pluralize(playlists.length, "playlist");
      const message = `Removed the ${ruleValueName(rule)} rule from ${where}`;
      const description = `The songs keep their ${action_type === "add_tag" ? "tag" : "rating"}.`;
      const connector_playlist_ids = playlists
        .filter(({ accessible }) => accessible)
        .map(({ playlistId }) => playlistId);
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
          }),
      });
    },
    // Some of the playlists can be done when one fails.
    onError: () => invalidateTags(queryClient, write.invalidates),
    // The toast names the rule, so the lists must be current first.
    meta: { ...write, errorLabel: "Couldn't remove the rule" },
  });
}

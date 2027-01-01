import { useMutation, useQueryClient } from "@tanstack/react-query";

import { invalidateTags } from "#/api/cache-tags";
import { ApiError } from "#/api/client";
import type { AssignmentActionType } from "#/api/generated/model";
import {
  deleteAssignmentApiV1PlaylistAssignmentsAssignmentIdDelete,
  restoreAssignmentApiV1PlaylistAssignmentsAssignmentIdRestorePost,
} from "#/api/generated/playlist-assignments/playlist-assignments";
import { CannotUndoError, useUndoToast } from "#/hooks/useUndoToast";
import { pluralize } from "#/lib/pluralize";
import { preferenceName } from "#/lib/preferences";

interface RulePlaylist {
  assignmentId: string;
  name: string;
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

/** "'Best', 'Chill'". */
const namesOf = (playlists: RulePlaylist[]) =>
  playlists.map((p) => `'${p.name}'`).join(", ");

const hasStatus = (error: unknown, status: number) =>
  error instanceof ApiError && error.status === status;

/** Calls the server for each playlist, and waits for every answer. */
async function forEachPlaylist(
  playlists: RulePlaylist[],
  call: (assignmentId: string) => Promise<unknown>,
) {
  const results = await Promise.allSettled(
    playlists.map(({ assignmentId }) => call(assignmentId)),
  );
  return results.flatMap((result, index) =>
    result.status === "rejected"
      ? [{ playlist: playlists[index], error: result.reason as unknown }]
      : [],
  );
}

/** Brings removed rules back. A second try finds the ones that are back already. */
async function restoreRules(playlists: RulePlaylist[]) {
  const failures = await forEachPlaylist(
    playlists,
    restoreAssignmentApiV1PlaylistAssignmentsAssignmentIdRestorePost,
  );
  const passing = failures.find(({ error }) => !hasStatus(error, 409));
  if (passing) throw passing.error;
  if (failures.length === 0) return;

  const taken = failures.map(({ playlist }) => playlist);
  const back = playlists.filter((p) => !taken.includes(p));
  throw new CannotUndoError(
    [
      `${namesOf(taken)} ${taken.length === 1 ? "has" : "have"} another rating rule now.`,
      back.length > 0 && `The rule is back on ${namesOf(back)}.`,
    ]
      .filter(Boolean)
      .join(" "),
  );
}

/** Removes a rule from all of its playlists, and offers to take that back. */
export function useRemovePlaylistRule() {
  const queryClient = useQueryClient();
  const undoToast = useUndoToast();
  const write = {
    invalidates: ["playlist-assignments", "operation-runs"],
    awaitInvalidation: true,
  } as const;
  // Some of the rules can have changed before the one that failed.
  const onError = () => invalidateTags(queryClient, write.invalidates);

  const restore = useMutation({
    mutationFn: restoreRules,
    onError,
    meta: { ...write, suppressErrorToast: true },
  });

  const remove = useMutation({
    /** Returns the playlists that still have the rule. */
    mutationFn: async ({ playlists }: PlaylistRule) => {
      const failures = (
        await forEachPlaylist(
          playlists,
          deleteAssignmentApiV1PlaylistAssignmentsAssignmentIdDelete,
        )
      ).filter(({ error }) => !hasStatus(error, 404));
      if (failures.length === playlists.length) throw failures[0].error;
      return failures.map(({ playlist }) => playlist);
    },
    onSuccess: (failed, rule) => {
      const removed = rule.playlists.filter((p) => !failed.includes(p));
      undoToast.show({
        message: `Removed the ${ruleValueName(rule)} rule from ${nameOf(removed)}`,
        description: [
          failed.length > 0 && `Couldn't remove it from ${namesOf(failed)}.`,
          `The songs keep their ${rule.action_type === "add_tag" ? "tag" : "rating"}.`,
        ]
          .filter(Boolean)
          .join(" "),
        undo: () => restore.mutateAsync(removed),
      });
    },
    onError,
    // The toast names the rule, so the lists must be current first.
    meta: { ...write, errorLabel: "Couldn't remove the rule" },
  });

  return {
    remove: (rule: PlaylistRule) => remove.mutate(rule),
    isPending: remove.isPending,
  };
}

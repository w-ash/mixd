import { useMutation } from "@tanstack/react-query";

import {
  forgetSameArtistAnswerApiV1ArtistsArtistIdAnswersOtherIdDelete as deleteAnswer,
  answerSameArtistApiV1ArtistsArtistIdAnswersOtherIdPut as putAnswer,
} from "#/api/generated/artists/artists";
import type { ComparedArtistSchema } from "#/api/generated/model/comparedArtistSchema";
import { useUndoToast } from "#/hooks/useUndoToast";
import { toasts } from "#/lib/toasts";

/** What the user says about another artist. Null takes back what they said. */
type Answer = "same" | "different" | null;

interface AnswerWrite {
  artistId: string;
  otherId: string;
  answer: Answer;
}

const send = ({ artistId, otherId, answer }: AnswerWrite): Promise<unknown> =>
  answer === null
    ? deleteAnswer(artistId, otherId)
    : putAnswer(artistId, otherId, { same: answer === "same" });

/**
 * Say whether another artist is the same as the one of the page. Each answer
 * offers an Undo, which brings back what the user had said before.
 *
 * An answer moves tracks and albums from one artist to the other, and only the
 * server knows the result. So the write is over when the page shows it.
 */
export function useArtistAnswer(artistId: string) {
  const undoToast = useUndoToast();
  const { mutateAsync, isPending } = useMutation({
    mutationFn: send,
    meta: {
      // Each read of an album depends on tracks, so it refreshes too.
      invalidates: ["artists", "tracks"],
      awaitInvalidation: true,
      suppressErrorToast: true,
    },
  });

  const say = async (
    otherId: string,
    answer: Answer,
    before: Answer,
    message: string,
  ) => {
    try {
      await mutateAsync({ artistId, otherId, answer });
    } catch (error) {
      toasts.error("Failed to save your answer", error);
      return;
    }
    undoToast.show({
      message,
      undo: () => mutateAsync({ artistId, otherId, answer: before }),
    });
  };

  return {
    isPending,
    /** Show another artist with the name as one with this one. */
    join: ({ id, name, decided_by }: ComparedArtistSchema) =>
      say(
        id,
        "same",
        decided_by === "user" ? "different" : null,
        `${name} is now shown as one artist`,
      ),
    /** Remember that another artist with the name is a different one. */
    keepApart: ({ id }: ComparedArtistSchema) =>
      say(id, "different", null, "Saved as different artists"),
    /** Take an artist out of the ones that this one includes. */
    separate: ({ id, name, decided_by }: ComparedArtistSchema) =>
      say(
        id,
        "different",
        decided_by === "user" ? "same" : null,
        `${name} is now shown on its own`,
      ),
  };
}

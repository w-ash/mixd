import { useIsMutating, useMutation } from "@tanstack/react-query";

import {
  answerSameArtistApiV1ArtistsArtistIdAnswersOtherIdPut as putAnswer,
  undoSameArtistAnswerApiV1ArtistsAnswersPut as putBack,
} from "#/api/generated/artists/artists";
import type { ComparedArtistSchema } from "#/api/generated/model/comparedArtistSchema";
import type { ReplacedAnswersSchema } from "#/api/generated/model/replacedAnswersSchema";
import { useUndoToast } from "#/hooks/useUndoToast";
import { toasts } from "#/lib/toasts";

const ANSWERS = "artist-answers";

/** An answer and an Undo go out one at a time, in the order of the clicks. */
const ANSWER_WRITE = {
  mutationKey: [ANSWERS],
  scope: { id: ANSWERS },
  meta: {
    // Each read of an album depends on tracks, so it refreshes too.
    invalidates: ["artists", "tracks"],
    awaitInvalidation: true,
    suppressErrorToast: true,
  },
} as const;

interface Answer {
  artistId: string;
  otherId: string;
  same: boolean;
}

/**
 * Say whether another artist is the same as the one of the page. Each answer
 * offers an Undo.
 *
 * An answer moves tracks and albums from one artist to the other, and only the
 * server knows the result. So the write is over when the page shows it. An answer
 * can also replace older ones about other artists. So the Undo sends back what
 * the server said it replaced.
 */
export function useArtistAnswer(artistId: string) {
  const undoToast = useUndoToast();
  const { mutateAsync: answer } = useMutation({
    ...ANSWER_WRITE,
    mutationFn: ({ artistId, otherId, same }: Answer) =>
      putAnswer(artistId, otherId, { same }),
  });
  const { mutateAsync: undo } = useMutation({
    ...ANSWER_WRITE,
    mutationFn: (replaced: ReplacedAnswersSchema) => putBack(replaced),
  });

  const say = async (otherId: string, same: boolean, message: string) => {
    try {
      const response = await answer({ artistId, otherId, same });
      if (response.status !== 200) return;
      undoToast.show({ message, undo: () => undo(response.data) });
    } catch (error) {
      toasts.error("Failed to save your answer", error);
    }
  };

  return {
    /** True while an answer or an Undo is out, from any row. */
    isPending: useIsMutating({ mutationKey: ANSWER_WRITE.mutationKey }) > 0,
    /** Show another artist with the name as one with this one. */
    join: ({ id, name }: ComparedArtistSchema) =>
      say(id, true, `${name} is now shown as one artist`),
    /** Remember that another artist with the name is a different one. */
    keepApart: ({ id }: ComparedArtistSchema) =>
      say(id, false, "Saved as different artists"),
    /** Take an artist out of the ones that this one includes. */
    separate: ({ id, name }: ComparedArtistSchema) =>
      say(id, false, `${name} is now shown on its own`),
  };
}

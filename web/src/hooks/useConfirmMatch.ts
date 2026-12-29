import { useQueryClient } from "@tanstack/react-query";

import {
  getGetTrackDetailApiV1TracksTrackIdGetQueryKey,
  useConfirmMappingApiV1TracksTrackIdMappingsMappingIdConfirmPatch,
} from "#/api/generated/tracks/tracks";
import { toasts } from "#/lib/toasts";

export interface ConfirmMatch {
  confirm: (mappingId: string) => void;
  isPending: boolean;
}

/** Records that a match is right, so that it is no longer doubtful. */
export function useConfirmMatch(
  trackId: string,
  /** Runs when the match is confirmed, and its button has gone. */
  onConfirmed: () => void,
): ConfirmMatch {
  const queryClient = useQueryClient();
  const { mutate, isPending } =
    useConfirmMappingApiV1TracksTrackIdMappingsMappingIdConfirmPatch({
      mutation: {
        onSuccess: async (response) => {
          if (response.status !== 200) return;
          const queryKey =
            getGetTrackDetailApiV1TracksTrackIdGetQueryKey(trackId);
          // The answer is the track, so an older read must not land on top of it.
          await queryClient.cancelQueries({ queryKey });
          queryClient.setQueryData(queryKey, response);
          toasts.success("Match confirmed");
          onConfirmed();
        },
        meta: { errorLabel: "Couldn't confirm the match" },
      },
    });
  return {
    confirm: (mappingId) => mutate({ trackId, mappingId }),
    isPending,
  };
}

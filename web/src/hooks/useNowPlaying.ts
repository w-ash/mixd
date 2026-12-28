import {
  focusManager,
  useMutation,
  useQueryClient,
} from "@tanstack/react-query";
import { useEffect, useRef, useState, useSyncExternalStore } from "react";

import { ApiError } from "#/api/client";
import type { NowPlayingSchema } from "#/api/generated/model/nowPlayingSchema";
import type { PlaybackAction } from "#/api/generated/model/playbackAction";
import {
  getGetNowPlayingApiV1NowPlayingGetQueryKey,
  type getNowPlayingApiV1NowPlayingGetResponse,
  steerPlaybackApiV1NowPlayingActionPost,
  useGetNowPlayingApiV1NowPlayingGet,
} from "#/api/generated/now-playing/now-playing";
import { afterAction, itemKey, type Playing } from "#/lib/now-playing";
import { toasts } from "#/lib/toasts";

const POLL_MS = 10_000;
/** Right after an action, the service can still name the song before it. */
const READ_AFTER_ACTION_MS = 1_000;
/** How long a refused button waits, if nothing changes on the device before. */
const REFUSAL_MS = 30_000;

const NOW_PLAYING_KEY = getGetNowPlayingApiV1NowPlayingGetQueryKey();

/** Only the user can end these, so time alone brings no other answer. */
const LASTING: ReadonlySet<NowPlayingSchema["state"]> = new Set([
  "not_connected",
  "reconnect",
  "scope_missing",
  "refused",
]);

type Response = getNowPlayingApiV1NowPlayingGetResponse;

/** Milliseconds until it is worth asking again, or `false` for "not by time". */
function pollInterval(answer: NowPlayingSchema | undefined): number | false {
  if (answer?.retry_after_seconds) return answer.retry_after_seconds * 1_000;
  return answer && LASTING.has(answer.state) ? false : POLL_MS;
}

const isSignedOut = (error: unknown) =>
  error instanceof ApiError && (error.status === 401 || error.status === 403);

/** The answer to show when mixd itself does not answer. */
const unreachable = (last: NowPlayingSchema): NowPlayingSchema => ({
  ...last,
  state: "unavailable",
  item: null,
  message: "mixd can't tell what plays right now.",
});

const FAILED: Record<PlaybackAction, string> = {
  pause: "Couldn't pause",
  resume: "Couldn't play",
  next: "Couldn't skip to the next song",
  previous: "Couldn't go back a song",
  seek: "Couldn't move in the song",
};

const subscribeToTab = (onChange: () => void) =>
  focusManager.subscribe(onChange);
const isTabVisible = () => focusManager.isFocused();

/** What the device does, as far as a refusal depends on it. */
const deviceKey = ({ state, item }: NowPlayingSchema) =>
  `${state} ${itemKey(item)}`;

interface Steer {
  action: PlaybackAction;
  positionMs?: number;
}

/**
 * What the user's streaming service plays, read again and again while the tab is
 * visible, and the actions on it. An action goes out once, and never while
 * another is out, because the service does not keep their order.
 */
export function useNowPlaying() {
  const queryClient = useQueryClient();
  const isVisible = useSyncExternalStore(subscribeToTab, isTabVisible);
  /** An action was sent, and the read that follows it was not. */
  const [isSettling, setIsSettling] = useState(false);
  const readTimer = useRef<ReturnType<typeof setTimeout>>(undefined);
  const [refusal, setRefusal] = useState<{ reason: string; on: string }>();

  const { data, dataUpdatedAt, isError } = useGetNowPlayingApiV1NowPlayingGet({
    query: {
      // A tab opened in the background waits. Later the polling itself stops
      // while the tab is hidden.
      enabled: ({ state }) => isVisible || state.data !== undefined,
      // The next read comes soon enough.
      retry: false,
      staleTime: ({ state }) => pollInterval(state.data?.data) || 0,
      refetchInterval: ({ state }) =>
        !isSettling &&
        !isSignedOut(state.error) &&
        pollInterval(state.data?.data),
    },
  });
  const last = data?.data;
  const answer = isError && last?.item ? unreachable(last) : last;

  const readCache = (): Playing | undefined => {
    const state = queryClient.getQueryState<Response>(NOW_PLAYING_KEY);
    return (
      state?.data && { answer: state.data.data, readAt: state.dataUpdatedAt }
    );
  };
  const writeCache = ({ answer, readAt }: Playing) =>
    queryClient.setQueryData<Response>(
      NOW_PLAYING_KEY,
      (old) => old && { ...old, data: answer },
      { updatedAt: readAt },
    );

  const { mutate, isPending, variables } = useMutation({
    mutationFn: ({ action, positionMs }: Steer) =>
      steerPlaybackApiV1NowPlayingActionPost(
        action,
        positionMs === undefined ? {} : { position_ms: positionMs },
      ),
    onMutate: async ({ action, positionMs }) => {
      clearTimeout(readTimer.current);
      setIsSettling(true);
      // A read that is out would show the time before the action.
      await queryClient.cancelQueries({ queryKey: NOW_PLAYING_KEY });
      const before = readCache();
      if (!before || action === "next" || action === "previous") return;
      const now = Date.now();
      writeCache({
        answer: afterAction(before, action, now, positionMs),
        readAt: now,
      });
      const shown = readCache();
      return () => {
        // An answer that arrived since then is newer than both.
        if (readCache()?.answer === shown?.answer) writeCache(before);
      };
    },
    onSuccess: ({ data: result }, { action }, takeBack) => {
      if (!("outcome" in result) || result.outcome === "done") return;
      takeBack?.();
      const reason = result.message ?? FAILED[action];
      toasts.message(reason, { id: "now-playing" });
      const current = readCache();
      if (
        current &&
        (result.outcome === "no_device" || result.outcome === "cannot_control")
      ) {
        setRefusal({ reason, on: deviceKey(current.answer) });
      }
    },
    onError: (error, { action }, takeBack) => {
      takeBack?.();
      toasts.error(FAILED[action], error, { id: "now-playing" });
    },
    onSettled: () => {
      readTimer.current = setTimeout(() => {
        setIsSettling(false);
        void queryClient.invalidateQueries({
          queryKey: NOW_PLAYING_KEY,
          refetchType: isTabVisible() ? "active" : "none",
        });
      }, READ_AFTER_ACTION_MS);
    },
    meta: { suppressErrorToast: true },
  });
  useEffect(() => () => clearTimeout(readTimer.current), []);

  useEffect(() => {
    if (!refusal) return;
    const timer = setTimeout(() => setRefusal(undefined), REFUSAL_MS);
    return () => clearTimeout(timer);
  }, [refusal]);

  /** Why an action can't work now, or `undefined` if it can. */
  const reasonAgainst = (action: PlaybackAction): string | undefined => {
    if (!answer) return undefined;
    if (refusal?.on === deviceKey(answer)) return refusal.reason;
    if (answer.blocked_actions.includes(action)) {
      return `${answer.service_label} doesn't allow this right now.`;
    }
    return undefined;
  };

  const steer = (action: PlaybackAction, positionMs?: number) => {
    if (isPending || reasonAgainst(action)) return;
    mutate({ action, positionMs });
  };

  return {
    answer,
    readAt: dataUpdatedAt,
    /** The action that waits for its answer. */
    steering: isPending ? variables.action : undefined,
    steer,
    reasonAgainst,
  };
}

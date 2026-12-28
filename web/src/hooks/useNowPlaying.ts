import {
  focusManager,
  useMutation,
  useQueryClient,
} from "@tanstack/react-query";
import { useEffect, useRef, useState, useSyncExternalStore } from "react";

import { authEnabled } from "#/api/auth";
import { ApiError } from "#/api/client";
import type { NowPlayingSchema } from "#/api/generated/model/nowPlayingSchema";
import type { PlaybackAction } from "#/api/generated/model/playbackAction";
import type { SteerResultSchema } from "#/api/generated/model/steerResultSchema";
import {
  getGetNowPlayingApiV1NowPlayingGetQueryKey,
  type getNowPlayingApiV1NowPlayingGetResponse,
  steerPlaybackApiV1NowPlayingActionPost,
  useGetNowPlayingApiV1NowPlayingGet,
} from "#/api/generated/now-playing/now-playing";
import { useAuthSession } from "#/hooks/useAuthSession";
import {
  afterAction,
  itemKey,
  type Playing,
  positionAt,
} from "#/lib/now-playing";
import { toasts } from "#/lib/toasts";

const POLL_MS = 10_000;
/** After a 401 for a user who is signed in: the token was missing or too old. */
const POLL_AFTER_401_MS = 60_000;
/** Right after an action, the service can still name the song before it. */
const READ_AFTER_ACTION_MS = 1_000;
/** How long a refused button waits, if nothing changes on the device before. */
const REFUSAL_MS = 30_000;
/** An action without an answer for this long counts as `no_answer`. */
const ACTION_LIMIT_MS = 15_000;

const NOW_PLAYING_KEY = getGetNowPlayingApiV1NowPlayingGetQueryKey();

/** Only the user can end these, so time alone brings no other answer. */
const LASTING: ReadonlySet<NowPlayingSchema["state"]> = new Set([
  "not_connected",
  "reconnect",
  "scope_missing",
  "refused",
]);

type Response = getNowPlayingApiV1NowPlayingGetResponse;

/** Milliseconds between two reads, or `false` for "not by time". */
function pollInterval(
  answer: NowPlayingSchema | undefined,
  error: unknown,
): number | false {
  if (error instanceof ApiError && error.status === 401) {
    return authEnabled && POLL_AFTER_401_MS;
  }
  if (error instanceof ApiError && error.status === 403) return false;
  return answer && LASTING.has(answer.state) ? false : POLL_MS;
}

/** The time before which the service asks for no requests, or 0. */
const notBefore = ({ answer, readAt }: Playing): number =>
  answer.retry_after_seconds ? readAt + answer.retry_after_seconds * 1_000 : 0;

/**
 * Whether `time` is still to come. A timer can stand still while the device
 * sleeps, so it starts anew when the tab is shown.
 */
function useIsBefore(time: number, isVisible: boolean): boolean {
  const [reached, setReached] = useState(0);
  useEffect(() => {
    if (!isVisible) return;
    const timer = setTimeout(
      () => setReached(time),
      Math.max(0, time - Date.now()),
    );
    return () => clearTimeout(timer);
  }, [time, isVisible]);
  return reached < time;
}

interface Steer {
  action: PlaybackAction;
  positionMs: number | undefined;
  serviceLabel: string;
}

/** Send an action, and stop waiting for its answer after a while. */
function sendAction({
  action,
  positionMs,
  serviceLabel,
}: Steer): Promise<SteerResultSchema> {
  const limit = new AbortController();
  const tooLate = new Promise<SteerResultSchema>((resolve) => {
    setTimeout(() => {
      resolve({
        outcome: "no_answer",
        message: `${serviceLabel} didn't answer in time.`,
        retry_after_seconds: null,
      });
      limit.abort();
    }, ACTION_LIMIT_MS);
  });
  const answer = steerPlaybackApiV1NowPlayingActionPost(
    action,
    { position_ms: positionMs },
    { signal: limit.signal },
  ).then(({ data }) => data as SteerResultSchema);
  return Promise.race([answer, tooLate]);
}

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
  /** After a skip, an answer from before this time can name the song before it. */
  const [songKnownFrom, setSongKnownFrom] = useState(0);
  const readTimer = useRef<ReturnType<typeof setTimeout>>(undefined);
  const [refusal, setRefusal] = useState<{ reason: string; on: string }>();

  const { data: session } = useAuthSession();
  const isSignedOut = authEnabled && !session;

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
  const cached = readCache();
  const isWaiting = useIsBefore(cached ? notBefore(cached) : 0, isVisible);

  const { data, dataUpdatedAt, isError } = useGetNowPlayingApiV1NowPlayingGet({
    query: {
      // While this is false, no tag, focus or network change reads either.
      enabled: isVisible && !isSignedOut && !isWaiting,
      // The next read comes soon enough.
      retry: false,
      // A tab that is shown reads at once.
      staleTime: 0,
      refetchInterval: ({ state }) =>
        !isSettling && pollInterval(state.data?.data, state.error),
    },
  });
  const last = data?.data;
  const answer = isError && last?.item ? unreachable(last) : last;
  const isSongKnown = dataUpdatedAt >= songKnownFrom;

  const { mutate, isPending, variables } = useMutation({
    // Offline, it must fail now. The default holds it back and sends it later.
    networkMode: "always",
    mutationFn: sendAction,
    onMutate: async ({ action, positionMs }) => {
      clearTimeout(readTimer.current);
      setIsSettling(true);
      // The read after this action is the one that names the song.
      if (action === "next" || action === "previous" || !isSongKnown) {
        setSongKnownFrom(Number.POSITIVE_INFINITY);
      }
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
    onSuccess: (result, { action }, takeBack) => {
      if (result.outcome === "done") return;
      takeBack?.();
      const reason = result.message ?? FAILED[action];
      toasts.message(reason, { id: "now-playing" });
      const current = readCache();
      if (!current) return;
      if (
        result.outcome === "no_device" ||
        result.outcome === "cannot_control"
      ) {
        setRefusal({ reason, on: deviceKey(current.answer) });
      } else if (result.retry_after_seconds) {
        // The wait counts for reads too, and the last song stays on screen.
        const now = Date.now();
        writeCache({
          answer: {
            ...current.answer,
            progress_ms: positionAt(current, now),
            message: reason,
            retry_after_seconds: result.retry_after_seconds,
          },
          readAt: now,
        });
      }
    },
    onError: (error, { action }, takeBack) => {
      takeBack?.();
      toasts.error(FAILED[action], error, { id: "now-playing" });
    },
    onSettled: () => {
      readTimer.current = setTimeout(() => {
        const now = Date.now();
        setIsSettling(false);
        setSongKnownFrom((from) => Math.min(from, now));
        void queryClient.invalidateQueries({ queryKey: NOW_PLAYING_KEY });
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
    if (isWaiting) {
      return answer.message ?? `${answer.service_label} asks mixd to wait.`;
    }
    if (refusal?.on === deviceKey(answer)) return refusal.reason;
    if (answer.blocked_actions.includes(action)) {
      return `${answer.service_label} doesn't allow this right now.`;
    }
    return undefined;
  };

  const steer = (action: PlaybackAction, positionMs?: number) => {
    if (!answer || isPending || reasonAgainst(action)) return;
    // The position is one in the song on screen, and a skip may have ended that.
    if (action === "seek" && !isSongKnown) return;
    mutate({ action, positionMs, serviceLabel: answer.service_label });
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

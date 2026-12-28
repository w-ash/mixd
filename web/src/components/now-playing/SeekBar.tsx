import { useEffect, useRef, useState } from "react";

import { Slider } from "#/components/ui/slider";
import { useNow } from "#/hooks/useNow";
import { formatDuration } from "#/lib/format";
import { type Playing, positionAt } from "#/lib/now-playing";

/** Several keys in a row make one seek. */
const SETTLE_MS = 400;
const STEP_MS = 5_000;

interface SeekBarProps {
  playing: Playing;
  onSeek: (positionMs: number) => void;
  disabledReason: string | undefined;
}

/** Where the song stands, counted on between two reads, and the way to move in it. */
export function SeekBar({ playing, onSeek, disabledReason }: SeekBarProps) {
  const now = useNow(playing.answer.state === "playing" ? 1_000 : 0);
  /** Where the user moved to, until it is sent. */
  const [target, setTarget] = useState<number>();
  const timer = useRef<ReturnType<typeof setTimeout>>(undefined);
  /** What can be done changes while the timer runs, so it calls the newest one. */
  const onSeekRef = useRef(onSeek);
  onSeekRef.current = onSeek;
  const isCutOff = useRef(false);
  const startAnew = () => {
    isCutOff.current = false;
  };
  const stopTimer = () => {
    clearTimeout(timer.current);
    timer.current = undefined;
  };
  useEffect(() => () => clearTimeout(timer.current), []);

  const position = target ?? positionAt(playing, now);
  const duration = playing.answer.item?.duration_ms;
  if (position === null) return null;

  const time = (ms: number) => (
    <span className="w-9 shrink-0 text-center font-mono text-xs text-text-muted tabular-nums">
      {formatDuration(ms)}
    </span>
  );
  if (!duration) return time(position);

  return (
    <>
      {time(position)}
      <Slider
        label="Position in the song"
        valueText={`${formatDuration(position)} of ${formatDuration(duration)}`}
        value={position}
        max={duration}
        step={STEP_MS}
        disabledReason={disabledReason}
        onValueChange={(next) => {
          stopTimer();
          setTarget(next);
        }}
        // A touch that the system takes away is no wish to seek, though Radix
        // commits it.
        onPointerDown={startAnew}
        onKeyDown={startAnew}
        onPointerCancel={() => {
          isCutOff.current = true;
        }}
        // A drag that ends where it began commits nothing.
        onLostPointerCapture={() => {
          if (timer.current === undefined) setTarget(undefined);
        }}
        onValueCommit={(next) => {
          if (isCutOff.current) return;
          stopTimer();
          timer.current = setTimeout(() => {
            timer.current = undefined;
            setTarget(undefined);
            onSeekRef.current(next);
          }, SETTLE_MS);
        }}
      />
      {time(duration)}
    </>
  );
}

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
          clearTimeout(timer.current);
          setTarget(next);
        }}
        onValueCommit={(next) => {
          clearTimeout(timer.current);
          timer.current = setTimeout(() => {
            setTarget(undefined);
            onSeek(next);
          }, SETTLE_MS);
        }}
      />
      {time(duration)}
    </>
  );
}

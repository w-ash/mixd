import {
  ChevronDown,
  ChevronUp,
  Info,
  Music,
  Pause,
  Play,
  SkipBack,
  SkipForward,
} from "lucide-react";
import { type ComponentProps, useState } from "react";
import { Link } from "react-router";

import type { NowPlayingSchema } from "#/api/generated/model/nowPlayingSchema";
import type { PlaybackAction } from "#/api/generated/model/playbackAction";
import { ConnectorIcon } from "#/components/shared/ConnectorIcon";
import { CoverArt } from "#/components/shared/CoverArt";
import { Button } from "#/components/ui/button";
import { IconButton } from "#/components/ui/icon-button";
import { useNowPlaying } from "#/hooks/useNowPlaying";
import {
  getStoredFolded,
  itemKey,
  type Playing,
  storeFolded,
} from "#/lib/now-playing";
import { cn } from "#/lib/utils";

import { SeekBar } from "./SeekBar";
import { SongMarks } from "./SongMarks";

/** Tells the page how much room to keep free, in `--now-playing-height`. */
function publishHeight(bar: HTMLElement) {
  const { style } = document.documentElement;
  const publish = () =>
    style.setProperty("--now-playing-height", `${bar.offsetHeight}px`);
  publish();
  const observer = new ResizeObserver(publish);
  observer.observe(bar);
  return () => {
    observer.disconnect();
    style.removeProperty("--now-playing-height");
  };
}

/** Title and artists, which open the song at the service. */
function Title({ answer }: { answer: NowPlayingSchema }) {
  const { item, service, service_label } = answer;
  if (!item) return null;
  const words = (
    <>
      <CoverArt src={item.image_url} icon={Music} className="size-11" />
      <span className="min-w-0">
        <span
          className="block truncate font-display text-sm font-medium text-text"
          title={item.title}
        >
          {item.title}
        </span>
        <span className="flex items-center gap-1 text-xs text-text-muted">
          <ConnectorIcon name={service} labelHidden />
          <span className="truncate">{item.artists.join(", ")}</span>
        </span>
      </span>
    </>
  );
  const className = "flex min-w-0 items-center gap-3 [grid-area:song]";
  if (!item.url) return <div className={className}>{words}</div>;
  return (
    <a
      href={item.url}
      target="_blank"
      rel="noreferrer"
      className={cn(
        className,
        "rounded-sm outline-none hover:[&_.font-display]:text-primary focus-visible:ring-[3px] focus-visible:ring-ring/50",
      )}
    >
      {words}
      <span className="sr-only">Open in {service_label}</span>
    </a>
  );
}

const REASONS: Partial<Record<NowPlayingSchema["state"], string>> = {
  scope_missing: "Reconnect to see and steer what plays.",
  reconnect: "The sign-in has ended. Reconnect to see what plays.",
  refused: "The service doesn't let mixd see what plays.",
  unavailable: "mixd can't tell what plays right now.",
};

const NEEDS_SIGN_IN: ReadonlySet<NowPlayingSchema["state"]> = new Set([
  "scope_missing",
  "reconnect",
]);

/** Why there is no song to show, and what the user can do about it. */
function Notice({
  answer: { state, message, service_label },
  isFolded,
}: {
  answer: NowPlayingSchema;
  isFolded: boolean;
}) {
  const text = message ?? REASONS[state];
  return (
    <div className="flex min-w-0 items-center gap-3 text-sm text-text-muted [grid-area:song]">
      <Info className="size-4 shrink-0" aria-hidden="true" />
      <span
        className={cn("min-w-0", isFolded && "truncate")}
        title={isFolded ? text : undefined}
      >
        {text}
      </span>
      {NEEDS_SIGN_IN.has(state) && (
        <Button variant="outline" size="sm" className="mobile-tap-area" asChild>
          <Link to="/settings/integrations">
            <span>
              Reconnect{" "}
              <span className="@max-3xl:sr-only">{service_label}</span>
            </span>
          </Link>
        </Button>
      )}
    </div>
  );
}

/**
 * What the user's streaming service plays, docked under the page: see it, steer
 * it, and rate or tag the song. It takes no space when nothing plays.
 */
export function NowPlayingBar({ className }: { className?: string }) {
  const live = useNowPlaying();
  const [isFolded, setIsFolded] = useState(getStoredFolded);
  /** The song that the user is marking. It stays while its menu or field is open. */
  const [held, setHeld] = useState<Playing>();

  const playing =
    held ?? (live.answer && { answer: live.answer, readAt: live.readAt });
  if (!playing) return null;
  const { answer } = playing;
  const { state, item, service } = answer;
  if (state === "nothing" || state === "not_connected") return null;

  const hasItem = (state === "playing" || state === "paused") && item !== null;
  const isOpen = hasItem && !isFolded;
  const song = hasItem &&
    item.kind === "song" &&
    item.song_id !== null && {
      service,
      songId: item.song_id,
      title: item.title,
    };

  const steerButton = (
    action: PlaybackAction,
    label: string,
    icon: ComponentProps<typeof IconButton>["children"],
  ) => (
    <IconButton
      label={label}
      tooltipSide="top"
      size={isFolded ? "icon-sm" : "icon"}
      disabledReason={live.reasonAgainst(action)}
      pending={live.steering === action}
      onClick={() => live.steer(action)}
    >
      {icon}
    </IconButton>
  );
  const playButton =
    state === "playing"
      ? steerButton("pause", "Pause", <Pause />)
      : steerButton("resume", "Play", <Play />);

  const toggleFold = () => {
    storeFolded(!isFolded);
    setIsFolded(!isFolded);
  };

  return (
    <section
      ref={publishHeight}
      aria-label="Now playing"
      className={cn(
        "@container z-30 border-t border-border bg-surface-sunken",
        className,
      )}
    >
      <div
        className={cn(
          "grid items-center gap-x-2 px-3",
          isOpen
            ? [
                "grid-cols-[minmax(0,1fr)_auto_auto] py-2",
                "[grid-template-areas:'song_controls_controls'_'seek_marks_fold']",
                "@min-[60rem]:grid-cols-[minmax(0,1fr)_minmax(0,26rem)_minmax(0,1fr)_auto] @min-[60rem]:gap-x-4 @min-[60rem]:px-4",
                "@min-[60rem]:[grid-template-areas:'song_controls_marks_fold'_'song_seek_marks_fold']",
              ]
            : [
                "grid-cols-[minmax(0,1fr)_auto_auto] [grid-template-areas:'song_controls_fold']",
                isFolded ? "h-10" : "min-h-12 py-2",
              ],
        )}
      >
        {isOpen && <Title answer={answer} />}
        {hasItem && isFolded && (
          <p className="truncate font-display text-sm text-text [grid-area:song]">
            {item.title}
            <span className="font-body text-text-muted">
              {item.artists.length > 0 && ` · ${item.artists.join(", ")}`}
            </span>
          </p>
        )}
        {hasItem && (
          <div className="flex items-center justify-center gap-1 [grid-area:controls]">
            {isOpen && steerButton("previous", "Previous", <SkipBack />)}
            {playButton}
            {isOpen && steerButton("next", "Next", <SkipForward />)}
          </div>
        )}
        {isOpen && (
          <div className="flex min-w-0 items-center gap-2 [grid-area:seek]">
            <SeekBar
              key={itemKey(item)}
              playing={playing}
              onSeek={(position) => live.steer("seek", position)}
              disabledReason={live.reasonAgainst("seek")}
            />
          </div>
        )}
        {isOpen && song && (
          <div className="flex min-w-0 items-center justify-end gap-1 [grid-area:marks]">
            <SongMarks
              song={song}
              onMarking={(isMarking) =>
                setHeld(isMarking ? playing : undefined)
              }
            />
          </div>
        )}
        {!hasItem && <Notice answer={answer} isFolded={isFolded} />}
        <IconButton
          label={isFolded ? "Unfold the player" : "Fold the player"}
          tooltipSide="top"
          aria-expanded={!isFolded}
          onClick={toggleFold}
          className="[grid-area:fold]"
        >
          {isFolded ? <ChevronUp /> : <ChevronDown />}
        </IconButton>
      </div>
    </section>
  );
}

import type { PlaySummarySchema } from "#/api/generated/model";
import {
  useGetPlaysHistogramApiV1PlaysHistogramGet,
  useListPlaysApiV1PlaysGet,
} from "#/api/generated/plays/plays";
import { STALE } from "#/api/query-client";
import { PlaysBarChart } from "#/components/plays/PlaysBarChart";
import { ConnectorIcon } from "#/components/shared/ConnectorIcon";
import { DetailSection } from "#/components/shared/detail";
import { ViewAllLink } from "#/components/shared/ViewAllLink";
import {
  browserTimezone,
  formatCount,
  formatDate,
  formatDateTime,
  formatRelativeTime,
} from "#/lib/format";
import { groupPlaysByDay } from "#/lib/play-feed";
import { pluralSuffix } from "#/lib/pluralize";

const DAYS_SHOWN = 5;
/** Plays to ask for, so that a song on repeat still fills the days. */
const PLAYS_READ = 50;
// Below this a chart reads as noise — the number above carries the story.
const MIN_CHART_PLAYS = 5;

/** The last days with a play: which day, how often, and who recorded it. */
function RecentDays({ trackId }: { trackId: string }) {
  const { data } = useListPlaysApiV1PlaysGet(
    { track_id: trackId, limit: PLAYS_READ },
    { query: { staleTime: STALE.FAST } },
  );
  const page = data?.status === 200 ? data.data : undefined;
  const days = groupPlaysByDay(page?.data ?? []);
  if (days.length === 0) return null;

  return (
    <ul
      aria-label="Recent plays"
      className="grid grid-cols-[minmax(7rem,auto)_1fr] gap-x-4 gap-y-2 text-sm"
    >
      {days.slice(0, DAYS_SHOWN).map(({ dayKey, label, rows: [run] }, i) => {
        // The page of plays can end within its last day.
        const isCut = page?.next_cursor && i === days.length - 1;
        return (
          <li key={dayKey} className="col-span-2 grid grid-cols-subgrid">
            <span title={formatDateTime(run.newestAt)}>
              {label}
              {run.count > 1 && (
                <span className="ml-1.5 font-mono text-xs text-text-muted">
                  ×{run.count}
                  {isCut && "+"}
                </span>
              )}
            </span>
            <span className="flex items-center gap-1">
              {run.sourceServices.map((name) => (
                <ConnectorIcon key={name} name={name} labelHidden />
              ))}
            </span>
          </li>
        );
      })}
    </ul>
  );
}

function PlaysChart({ trackId }: { trackId: string }) {
  const { data } = useGetPlaysHistogramApiV1PlaysHistogramGet(
    { track_id: trackId, tz: browserTimezone() },
    { query: { staleTime: STALE.FAST } },
  );
  if (data?.status !== 200) return null;
  return <PlaysBarChart bins={data.data.bins} bucket={data.data.bucket} />;
}

interface TrackPlaysSectionProps {
  trackId: string;
  summary: PlaySummarySchema;
}

/**
 * How much the user plays a track: the number and its dates, the plays over
 * time, the last days, and the way to all of them.
 */
export function TrackPlaysSection({
  trackId,
  summary: { total_plays, first_played, last_played },
}: TrackPlaysSectionProps) {
  if (total_plays === 0) {
    return (
      <DetailSection title="Listening">
        <p className="text-sm text-text-muted">
          No plays yet. They show here after the next import.
        </p>
      </DetailSection>
    );
  }

  return (
    <DetailSection title="Listening">
      <p className="font-display text-2xl font-semibold tabular-nums text-text">
        {formatCount(total_plays)} play{pluralSuffix(total_plays)}
      </p>
      {last_played && (
        <p className="text-sm text-text-muted">
          <span title={formatDateTime(last_played)}>
            {total_plays > 1 ? "Last played" : "Played"}{" "}
            {formatRelativeTime(last_played)}
          </span>
          {total_plays > 1 &&
            first_played &&
            ` · first on ${formatDate(first_played)}`}
        </p>
      )}
      {total_plays > 1 && (
        <div className="mt-5 space-y-5">
          {total_plays >= MIN_CHART_PLAYS && <PlaysChart trackId={trackId} />}
          <RecentDays trackId={trackId} />
          <ViewAllLink to={`/library/plays?track_id=${trackId}`}>
            View all plays
          </ViewAllLink>
        </div>
      )}
    </DetailSection>
  );
}

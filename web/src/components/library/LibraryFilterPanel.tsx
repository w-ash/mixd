import { ChevronDown, X } from "lucide-react";
import type { ConnectorMetadataSchema } from "#/api/generated/model/connectorMetadataSchema";
import type { TrackFacetsSchema } from "#/api/generated/model/trackFacetsSchema";
import { PreferenceToggle } from "#/components/shared/PreferenceToggle";
import { TagFilter } from "#/components/shared/TagFilter";
import { Button } from "#/components/ui/button";
import { Input } from "#/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "#/components/ui/select";
import { Sheet } from "#/components/ui/sheet";
import { useIsMobile } from "#/hooks/useIsMobile";
import {
  ANY_PLAY_COUNT,
  type LibraryFilters,
  OUTSIDE_LIBRARY,
  type SetLibraryFilter,
  type SetLibraryFilters,
} from "#/hooks/useLibraryFilters";
import {
  findRecencyPreset,
  PLAY_COUNT_PRESETS,
  RECENCY_ANY,
  RECENCY_PRESETS,
} from "#/lib/play-filters";
import { PREFERENCES } from "#/lib/preferences";
import { cn } from "#/lib/utils";

interface LibraryFilterPanelProps {
  expanded: boolean;
  /**
   * Called when the panel dismisses itself — only fires from the mobile
   * Sheet (backdrop click / ESC). The desktop disclosure stays in the DOM
   * either way and ignores this callback.
   */
  onClose?: () => void;
  filters: LibraryFilters;
  setFilter: SetLibraryFilter;
  /** Play-count and recency each write two params, so they go in one call. */
  setFilters: SetLibraryFilters;
  /** Connector options for the Source select. */
  connectors: ConnectorMetadataSchema[];
  /** Optional per-facet counts (from `GET /tracks?include_facets=true`).
   * When present, each filter option renders its count inline. */
  facets?: TrackFacetsSchema | null;
}

/** The option of the play-count select that the filters are on. */
function playCountValue({
  outsideLibrary,
  neverPlayed,
  minPlays,
}: LibraryFilters): string {
  if (outsideLibrary) return "out";
  if (neverPlayed) return "never";
  if (minPlays === null) return "any";
  return PLAY_COUNT_PRESETS.includes(minPlays) ? String(minPlays) : "custom";
}

/**
 * Grouped filter panel for the Library page.
 *
 * Renders two ways depending on the viewport:
 *
 * - **Desktop** (≥ 1024px) — an inline collapsible disclosure below the
 *   toolbar, controlled by the parent's `expanded` prop. The DOM stays
 *   mounted whether expanded or collapsed; CSS handles the slide.
 * - **Mobile** (< 1024px) — a bottom-anchored `<Sheet>` opened by the same
 *   `expanded` prop. Dismissed via `onClose` (backdrop / ESC / close button).
 *
 * All state is URL-driven: `filters` comes from `useLibraryFilters()` in the
 * parent and the setters write straight back to the search params. This
 * component owns no state of its own.
 */
export function LibraryFilterPanel({
  expanded,
  onClose,
  filters,
  setFilter,
  setFilters,
  connectors,
  facets,
}: LibraryFilterPanelProps) {
  const isMobile = useIsMobile();

  const { minPlays, playedWithin, notPlayedWithin } = filters;
  const playCount = playCountValue(filters);
  const recencyValue =
    findRecencyPreset(playedWithin, notPlayedWithin)?.value ?? RECENCY_ANY;

  // Helper: "(N)" suffix for a facet option, or empty string when no facet
  // data is loaded. Keeps call sites concise.
  const count = (dim: "preference" | "liked" | "connector", key: string) =>
    facets ? ` (${facets[dim][key] ?? 0})` : "";

  const sections = (
    <>
      <FilterSection label="Preference">
        <div className="flex flex-col items-start gap-1.5">
          <PreferenceToggle
            value={filters.preference}
            onChange={(value) => setFilter("preference", value)}
          />
          {facets && (
            <div className="flex gap-3 font-mono text-xs text-text-muted">
              {PREFERENCES.map(({ value: state }) => (
                <span
                  key={state}
                  className={cn(
                    "tabular-nums",
                    facets.preference[state] === 0 && "opacity-50",
                  )}
                >
                  {state} ({facets.preference[state] ?? 0})
                </span>
              ))}
            </div>
          )}
        </div>
      </FilterSection>

      <FilterSection label="Tags">
        <TagFilter
          tags={filters.tags}
          mode={filters.tagMode}
          onTagsChange={(tags) => setFilter("tags", tags)}
          onModeChange={(mode) => setFilter("tagMode", mode)}
        />
      </FilterSection>

      <FilterSection label="Plays">
        <div className="flex flex-wrap items-center gap-3">
          <Select
            value={playCount}
            onValueChange={(value) => {
              if (value === "any") setFilters(ANY_PLAY_COUNT);
              else if (value === "out") setFilters(OUTSIDE_LIBRARY);
              else if (value === "never") {
                setFilters({ ...ANY_PLAY_COUNT, neverPlayed: true });
              } else if (value !== "custom") {
                setFilters({ ...ANY_PLAY_COUNT, minPlays: Number(value) });
              }
            }}
          >
            <SelectTrigger aria-label="Filter by play count" className="w-40">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="any">Any play count</SelectItem>
              <SelectItem value="never">Never played</SelectItem>
              <SelectItem value="out">Not in library</SelectItem>
              {PLAY_COUNT_PRESETS.map((n) => (
                <SelectItem key={n} value={String(n)}>
                  {n}+ plays
                </SelectItem>
              ))}
              {playCount === "custom" && (
                <SelectItem value="custom">{minPlays}+ plays</SelectItem>
              )}
            </SelectContent>
          </Select>

          <div className="flex items-center gap-1.5">
            <label
              htmlFor="library-min-plays"
              className="text-xs text-text-muted"
            >
              Min
            </label>
            <Input
              id="library-min-plays"
              type="number"
              min={1}
              className="w-20"
              value={minPlays ?? ""}
              onChange={(e) => {
                const raw = e.target.value;
                setFilters({
                  ...ANY_PLAY_COUNT,
                  minPlays: raw === "" ? null : Math.max(1, Number(raw)),
                });
              }}
              aria-label="Minimum play count"
            />
          </div>

          <Select
            value={recencyValue}
            onValueChange={(value) => {
              const preset = RECENCY_PRESETS.find((p) => p.value === value);
              setFilters({
                playedWithin: preset?.playedWithin ?? null,
                notPlayedWithin: preset?.notPlayedWithin ?? null,
                outsideLibrary: false,
              });
            }}
          >
            <SelectTrigger aria-label="Filter by play recency" className="w-48">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value={RECENCY_ANY}>Any time</SelectItem>
              {RECENCY_PRESETS.map((preset) => (
                <SelectItem key={preset.value} value={preset.value}>
                  {preset.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
      </FilterSection>

      <FilterSection label="Source">
        <div className="flex flex-wrap items-center gap-3">
          <Select
            value={filters.liked ?? "all"}
            onValueChange={(value) =>
              setFilter(
                "liked",
                value === "all" ? null : (value as "true" | "false"),
              )
            }
          >
            <SelectTrigger aria-label="Filter by liked status" className="w-40">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">All tracks</SelectItem>
              <SelectItem value="true">
                Liked{count("liked", "true")}
              </SelectItem>
              <SelectItem value="false">
                Not liked{count("liked", "false")}
              </SelectItem>
            </SelectContent>
          </Select>

          <Select
            value={filters.connector ?? "all"}
            onValueChange={(value) =>
              setFilter("connector", value === "all" ? null : value)
            }
          >
            <SelectTrigger aria-label="Filter by connector" className="w-40">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">All connectors</SelectItem>
              {connectors.map((c) => (
                <SelectItem key={c.name} value={c.name}>
                  {c.display_name}
                  {count("connector", c.name)}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
      </FilterSection>
    </>
  );

  if (isMobile) {
    return (
      <Sheet
        open={expanded}
        onClose={() => onClose?.()}
        ariaLabel="Library filters"
      >
        <div className="flex items-center justify-between">
          <h2 className="font-display text-base font-semibold text-text">
            Filters
          </h2>
          {/* Not an `IconButton`: its tooltip would open behind this native dialog. */}
          <Button
            variant="ghost"
            size="icon"
            aria-label="Close filters"
            onClick={() => onClose?.()}
          >
            <X className="size-4" aria-hidden="true" />
          </Button>
        </div>
        <div className="mt-4 max-h-[70svh] space-y-4 overflow-y-auto pb-4">
          {sections}
        </div>
      </Sheet>
    );
  }

  return (
    <div
      id="library-filter-panel"
      data-state={expanded ? "open" : "closed"}
      inert={!expanded}
      className={cn(
        "overflow-hidden transition-[max-height,opacity,margin] duration-150 ease-out",
        expanded ? "mb-6 max-h-[800px] opacity-100" : "mb-0 max-h-0 opacity-0",
      )}
    >
      <div
        className={cn(
          "rounded-lg border border-border-muted bg-surface-sunken/50 p-5",
          "space-y-4",
        )}
      >
        {sections}
      </div>
    </div>
  );
}

interface FilterSectionProps {
  label: string;
  children: React.ReactNode;
}

function FilterSection({ label, children }: FilterSectionProps) {
  return (
    <div className="flex flex-col gap-2">
      <h3 className="font-display text-xs uppercase tracking-wider text-text-muted">
        {label}
      </h3>
      {children}
    </div>
  );
}

/**
 * Chevron icon the parent toolbar button uses to reflect expand/collapse
 * state. Export so the Library page can reuse the same visual.
 */
export function FilterPanelChevron({ expanded }: { expanded: boolean }) {
  return (
    <ChevronDown
      className={cn(
        "size-3.5 transition-transform duration-150",
        expanded && "rotate-180",
      )}
      aria-hidden="true"
    />
  );
}

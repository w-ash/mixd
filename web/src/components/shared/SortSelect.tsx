import type { TableSort } from "#/components/shared/SortableHead";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "#/components/ui/select";
import { type SortDirection, toSortParam } from "#/hooks/sort-param";

export interface SortOption<F extends string> {
  field: F;
  dir: SortDirection;
  /** Names the order, for example "Most tracks". */
  label: string;
}

interface SortSelectProps<F extends string> {
  /** Accessible name, for example "Sort playlists". */
  label: string;
  sort: Pick<TableSort<F>, "field" | "dir" | "onSort">;
  options: readonly SortOption<F>[];
}

/**
 * Sort menu for a card list, which has no column headers to click. It hides at
 * the width where `ResponsiveTable` shows the table, so it needs an `@container`
 * around it, as wide as the list. An order that only a column header gives is no
 * option, and shows as "Sort".
 */
export function SortSelect<F extends string>({
  label,
  sort,
  options,
}: SortSelectProps<F>) {
  const current = toSortParam(sort);
  const isOption = options.some((option) => toSortParam(option) === current);
  return (
    <Select
      value={isOption ? current : ""}
      onValueChange={(value) => {
        const option = options.find((o) => toSortParam(o) === value);
        if (option) sort.onSort(option.field, option.dir);
      }}
    >
      <SelectTrigger
        aria-label={label}
        className="mobile-tap-area w-38 after:min-w-full @min-[672px]:hidden"
      >
        <SelectValue placeholder="Sort" />
      </SelectTrigger>
      <SelectContent position="popper" align="end">
        {options.map((option) => (
          <SelectItem key={toSortParam(option)} value={toSortParam(option)}>
            {option.label}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

import * as React from "react"

import { cn } from "#/lib/utils"

/**
 * How a column gives way when the table is narrow. Set the same value on the
 * column's `TableHead` and on each of its `TableCell`s. Columns without a value
 * keep the width of their content.
 *
 * - `flex` takes the free space and truncates, down to 144px. Give each table
 *   one, and put the full text in the cell's `title`. When two columns flex,
 *   split the space with width classes that add up to the whole, such as `w-3/5`
 *   and `w-2/5`. Hide enough of the other columns that the minimum always fits.
 * - `hide-first` shows only when the table is 1200px wide or more.
 * - `hide-middle` shows only when the table is 1024px wide or more.
 * - `hide-second` shows only when the table is 896px wide or more.
 */
const columnFit = {
  flex: "w-full min-w-36 max-w-0 truncate",
  "hide-first": "hidden @min-[75rem]/table:table-cell",
  "hide-middle": "hidden @5xl/table:table-cell",
  "hide-second": "hidden @4xl/table:table-cell",
} as const

type ColumnFit = keyof typeof columnFit
type ColumnFitProps = { fit?: ColumnFit }

function Table({ className, ...props }: React.ComponentProps<"table">) {
  return (
    <div
      data-slot="table-container"
      className="@container/table relative w-full overflow-x-auto"
    >
      <table
        data-slot="table"
        className={cn("w-full caption-bottom text-sm", className)}
        {...props}
      />
    </div>
  )
}

function TableHeader({ className, ...props }: React.ComponentProps<"thead">) {
  return (
    <thead
      data-slot="table-header"
      className={cn("[&_tr]:border-b", className)}
      {...props}
    />
  )
}

function TableBody({ className, ...props }: React.ComponentProps<"tbody">) {
  return (
    <tbody
      data-slot="table-body"
      className={cn("[&_tr:last-child]:border-0", className)}
      {...props}
    />
  )
}

function TableRow({ className, ...props }: React.ComponentProps<"tr">) {
  return (
    <tr
      data-slot="table-row"
      className={cn(
        "border-b transition-colors hover:bg-muted/50 data-[state=selected]:bg-muted",
        className
      )}
      {...props}
    />
  )
}

function TableHead({
  className,
  fit,
  ...props
}: React.ComponentProps<"th"> & ColumnFitProps) {
  return (
    <th
      data-slot="table-head"
      className={cn(
        "h-10 px-2 text-left align-middle font-display text-xs font-medium whitespace-nowrap text-muted-foreground [&:has([role=checkbox])]:pr-0 [&>[role=checkbox]]:translate-y-[2px]",
        fit && columnFit[fit],
        className
      )}
      {...props}
    />
  )
}

function TableCell({
  className,
  fit,
  ...props
}: React.ComponentProps<"td"> & ColumnFitProps) {
  return (
    <td
      data-slot="table-cell"
      className={cn(
        "p-2 align-middle whitespace-nowrap [&:has([role=checkbox])]:pr-0 [&>[role=checkbox]]:translate-y-[2px]",
        fit && columnFit[fit],
        className
      )}
      {...props}
    />
  )
}

export {
  type ColumnFit,
  Table,
  TableHeader,
  TableBody,
  TableHead,
  TableRow,
  TableCell,
}

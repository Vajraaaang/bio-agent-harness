import {
  createColumnHelper,
  flexRender,
  getCoreRowModel,
  type SortingState,
  type Updater,
  useReactTable,
} from "@tanstack/react-table";
import { useMemo } from "react";
import type { ResultRow } from "../types";
import {
  downloadRowsAsCsv,
  formatCellValue,
  isProportionColumn,
  sortRowsNaturally,
} from "./format";

const columnHelper = createColumnHelper<ResultRow>();

interface Props {
  rows: ResultRow[];
  columns?: string[];
  totalRows: number;
  matchedRows: number;
  offset: number;
  limit: number;
  orderBy: string;
  desc: boolean;
  search: string;
  isDeTable?: boolean;
  tableName?: string;
  csvUrl?: string | null;
  onSearchChange: (next: string) => void;
  onSortChange: (orderBy: string, desc: boolean) => void;
  onPageChange: (nextOffset: number) => void;
  selectedFeature: string | null;
  onSelectFeature: (featureId: string) => void;
}

export default function ResultsTable({
  rows,
  columns: columnNames,
  totalRows,
  matchedRows,
  offset,
  limit,
  orderBy,
  desc,
  search,
  isDeTable,
  tableName,
  csvUrl,
  onSearchChange,
  onSortChange,
  onPageChange,
  selectedFeature,
  onSelectFeature,
}: Props) {
  const firstRow = rows[0] as unknown as Record<string, unknown> | undefined;
  const inferredDeShape =
    typeof isDeTable === "boolean"
      ? isDeTable
      : !firstRow ||
        ("feature_id" in firstRow &&
          ("effect" in firstRow || "q_value" in firstRow || "p_value" in firstRow));

  const orderedKeys = useMemo(() => {
    if (Array.isArray(columnNames) && columnNames.length > 0) {
      return columnNames;
    }
    if (!firstRow) return [];
    const keys = Object.keys(firstRow);
    const priority = (k: string) => {
      const low = k.toLowerCase();
      if (["stage", "feature_id", "finding", "check", "earlier", "later", "program", "batch", "capture"].includes(low)) {
        return 0;
      }
      return 1;
    };
    return [...keys].sort((a, b) => priority(a) - priority(b));
  }, [columnNames, firstRow]);

  const displayRows = useMemo(() => {
    if (inferredDeShape || orderBy) return rows;
    if (!firstRow) return rows;
    const sorted = sortRowsNaturally(
      orderedKeys,
      rows as unknown as Array<Record<string, unknown>>,
    );
    return sorted as unknown as ResultRow[];
  }, [rows, inferredDeShape, orderBy, firstRow, orderedKeys]);

  const sorting: SortingState = useMemo(
    () => (orderBy ? [{ id: orderBy, desc }] : []),
    [orderBy, desc],
  );

  const percentCols = useMemo(() => {
    const out = new Set<string>();
    if (inferredDeShape || !firstRow) return out;
    const rawRows = displayRows as unknown as Array<Record<string, unknown>>;
    for (const key of orderedKeys) {
      if (
        isProportionColumn(
          key,
          rawRows.map((r) => r[key]),
        )
      ) {
        out.add(key);
      }
    }
    return out;
  }, [inferredDeShape, firstRow, displayRows, orderedKeys]);

  const columns = useMemo(() => {
    if (inferredDeShape) {
      return [
        columnHelper.accessor("feature_id", { header: "Feature" }),
        columnHelper.accessor("effect", {
          header: "log2FC",
          cell: (info) => (info.getValue() != null ? Number(info.getValue()).toFixed(3) : "—"),
        }),
        columnHelper.accessor("p_value", {
          header: "p-value",
          cell: (info) =>
            info.getValue() != null ? Number(info.getValue()).toExponential(2) : "—",
        }),
        columnHelper.accessor("q_value", {
          header: "q-value (BH)",
          cell: (info) =>
            info.getValue() != null ? Number(info.getValue()).toExponential(2) : "—",
        }),
      ];
    }
    if (orderedKeys.length === 0) return [];
    return orderedKeys.map((key) =>
      columnHelper.accessor((row) => (row as unknown as Record<string, unknown>)[key], {
        id: key,
        header: key,
        cell: (info) =>
          formatCellValue(info.getValue(), {
            asPercent: percentCols.has(key),
            column: key,
          }),
      }),
    );
  }, [inferredDeShape, orderedKeys, percentCols]);

  function handleSortingChange(updater: Updater<SortingState>) {
    const next = typeof updater === "function" ? updater(sorting) : updater;
    if (next.length > 0) {
      onSortChange(next[0].id, Boolean(next[0].desc));
    } else {
      onSortChange(inferredDeShape ? "q_value" : "", false);
    }
  }

  const table = useReactTable({
    data: displayRows,
    columns,
    state: { sorting },
    manualSorting: true,
    onSortingChange: handleSortingChange,
    getCoreRowModel: getCoreRowModel(),
  });

  const canPrev = offset > 0;
  const canNext = offset + limit < matchedRows;

  function handleClientCsvDownload() {
    if (orderedKeys.length === 0) return;
    downloadRowsAsCsv(
      tableName || "findings-table.csv",
      orderedKeys,
      displayRows as unknown as Array<Record<string, unknown>>,
    );
  }

  return (
    <div className="studio-card space-y-2.5 p-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2">
          {tableName && (
            <span className="text-xs font-semibold text-[var(--ink)]">{tableName}</span>
          )}
          <span data-testid="table-total-count" className="text-xs text-[var(--muted)]">
            {inferredDeShape
              ? `Universe: ${totalRows.toLocaleString()} genes (${matchedRows.toLocaleString()} matched)`
              : `${totalRows.toLocaleString()} rows (${matchedRows.toLocaleString()} matched)`}
          </span>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <label htmlFor="gene-filter" className="text-xs font-medium text-[var(--muted)]">
            {inferredDeShape ? "Filter gene symbol" : "Filter rows"}
          </label>
          <input
            id="gene-filter"
            value={search}
            onChange={(e) => onSearchChange(e.target.value)}
            placeholder={inferredDeShape ? "e.g. TP53" : "Search values..."}
            className="studio-input text-xs"
          />
          {csvUrl ? (
            <a href={csvUrl} download className="studio-btn py-1 text-[11px]">
              Download CSV
            </a>
          ) : (
            rows.length > 0 && (
              <button
                type="button"
                onClick={handleClientCsvDownload}
                className="studio-btn py-1 text-[11px]"
              >
                Download CSV
              </button>
            )
          )}
        </div>
      </div>

      <div className="max-h-96 overflow-auto rounded-lg border border-[var(--border)]">
        <table className="report-table text-left text-xs">
          <thead>
            {table.getHeaderGroups().map((hg) => (
              <tr key={hg.id}>
                {hg.headers.map((header) => {
                  const sorted = header.column.getIsSorted();
                  return (
                    <th key={header.id}>
                      <button
                        type="button"
                        onClick={header.column.getToggleSortingHandler()}
                        className="font-semibold text-[var(--ink)] hover:opacity-80"
                      >
                        {flexRender(header.column.columnDef.header, header.getContext())}
                        {sorted === "asc" ? " ↑" : sorted === "desc" ? " ↓" : ""}
                      </button>
                    </th>
                  );
                })}
              </tr>
            ))}
          </thead>
          <tbody>
            {table.getRowModel().rows.length === 0 ? (
              <tr>
                <td colSpan={Math.max(1, columns.length)} className="py-6 text-center text-[var(--muted)]">
                  No matching rows.
                </td>
              </tr>
            ) : (
              table.getRowModel().rows.map((row) => {
                const rawRow = row.original as unknown as Record<string, unknown>;
                const fid = String(row.original.feature_id ?? Object.values(rawRow)[0] ?? row.id);
                const isSelected = Boolean(selectedFeature) && fid === selectedFeature;
                return (
                  <tr
                    key={row.id}
                    onClick={() => onSelectFeature(fid)}
                    className={`cursor-pointer ${
                      isSelected ? "bg-[var(--warn-soft)]" : "hover:bg-[var(--soft)]"
                    }`}
                  >
                    {row.getVisibleCells().map((cell) => (
                      <td key={cell.id} className="tabular-num">
                        {flexRender(cell.column.columnDef.cell, cell.getContext())}
                      </td>
                    ))}
                  </tr>
                );
              })
            )}
          </tbody>
        </table>
      </div>

      <div className="flex items-center justify-between text-xs text-[var(--muted)]">
        <span>
          Showing {matchedRows === 0 ? 0 : offset + 1}–{Math.min(matchedRows, offset + rows.length)}{" "}
          of {matchedRows.toLocaleString()}
        </span>
        <div className="flex gap-2">
          <button
            type="button"
            disabled={!canPrev}
            onClick={() => onPageChange(Math.max(0, offset - limit))}
            className="studio-btn px-2.5 py-1"
          >
            Previous
          </button>
          <button
            type="button"
            disabled={!canNext}
            onClick={() => onPageChange(offset + limit)}
            className="studio-btn px-2.5 py-1"
          >
            Next
          </button>
        </div>
      </div>
    </div>
  );
}

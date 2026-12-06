import {
  createColumnHelper,
  flexRender,
  getCoreRowModel,
  getSortedRowModel,
  type SortingState,
  useReactTable,
} from "@tanstack/react-table";
import { useMemo, useState } from "react";
import type { ResultRow } from "../types";

const columnHelper = createColumnHelper<ResultRow>();

interface Props {
  rows: ResultRow[];
  totalRows: number;
  search: string;
  onSearchChange: (next: string) => void;
  selectedFeature: string | null;
  onSelectFeature: (featureId: string) => void;
}

export default function ResultsTable({
  rows,
  totalRows,
  search,
  onSearchChange,
  selectedFeature,
  onSelectFeature,
}: Props) {
  const [sorting, setSorting] = useState<SortingState>([{ id: "q_value", desc: false }]);

  const columns = useMemo(
    () => [
      columnHelper.accessor("feature_id", { header: "Feature" }),
      columnHelper.accessor("effect", {
        header: "log2FC",
        cell: (info) => (info.getValue() != null ? Number(info.getValue()).toFixed(3) : "—"),
      }),
      columnHelper.accessor("p_value", {
        header: "p-value",
        cell: (info) => (info.getValue() != null ? Number(info.getValue()).toExponential(2) : "—"),
      }),
      columnHelper.accessor("q_value", {
        header: "q-value (BH)",
        cell: (info) => (info.getValue() != null ? Number(info.getValue()).toExponential(2) : "—"),
      }),
    ],
    [],
  );

  const table = useReactTable({
    data: rows,
    columns,
    state: { sorting },
    onSortingChange: setSorting,
    getCoreRowModel: getCoreRowModel(),
    getSortedRowModel: getSortedRowModel(),
  });

  return (
    <div className="space-y-2 rounded-lg border border-slate-700 bg-slate-900 p-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <span data-testid="table-total-count" className="text-xs text-slate-300">
          Universe: {totalRows.toLocaleString()} genes
        </span>
        <div className="flex items-center gap-2">
          <label htmlFor="gene-filter" className="text-xs font-medium text-slate-300">
            Filter gene symbol
          </label>
          <input
            id="gene-filter"
            value={search}
            onChange={(e) => onSearchChange(e.target.value)}
            placeholder="e.g. TP53"
            className="rounded border border-slate-600 bg-slate-950 px-2 py-1 text-sm text-slate-100"
          />
        </div>
      </div>
      <div className="max-h-72 overflow-auto">
        <table className="w-full text-left text-xs text-slate-200">
          <thead className="sticky top-0 bg-slate-800 text-slate-300">
            {table.getHeaderGroups().map((hg) => (
              <tr key={hg.id}>
                {hg.headers.map((header) => (
                  <th key={header.id} className="px-2 py-2">
                    <button
                      type="button"
                      onClick={header.column.getToggleSortingHandler()}
                      className="font-semibold hover:text-sky-300"
                    >
                      {flexRender(header.column.columnDef.header, header.getContext())}
                    </button>
                  </th>
                ))}
              </tr>
            ))}
          </thead>
          <tbody>
            {table.getRowModel().rows.map((row) => {
              const fid = row.original.feature_id;
              const isSelected = fid === selectedFeature;
              return (
                <tr
                  key={row.id}
                  onClick={() => onSelectFeature(fid)}
                  className={`cursor-pointer border-t border-slate-800 ${
                    isSelected ? "bg-amber-950/60" : "hover:bg-slate-800/60"
                  }`}
                >
                  {row.getVisibleCells().map((cell) => (
                    <td key={cell.id} className="px-2 py-1.5">
                      {flexRender(cell.column.columnDef.cell, cell.getContext())}
                    </td>
                  ))}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}

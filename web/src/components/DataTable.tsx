import type { ReactNode } from "react";
import type { ListColumn } from "../contract";

type DataTableProps<Row> = {
  caption: string;
  columns: ListColumn[];
  rows: Row[];
  rowKey: (row: Row) => string;
  cell: (row: Row, column: ListColumn) => ReactNode;
  /** The row's element id, for links that target one row. */
  rowId?: (row: Row) => string;
};

// Explicit roles: the stacked-card layout changes `display`, which would otherwise drop table semantics.
export function DataTable<Row>({ caption, columns, rows, rowKey, cell, rowId }: DataTableProps<Row>) {
  return (
    <div className="op-data-table-frame">
      <table className="op-data-table" role="table">
        <caption className="op-visually-hidden">{caption}</caption>
        <thead role="rowgroup">
          <tr role="row">
            {columns.map((column) => (
              <th key={column.id} scope="col" role="columnheader" data-priority={column.priority}
                data-column={column.id}>
                {column.label}
              </th>
            ))}
          </tr>
        </thead>
        <tbody role="rowgroup">
          {rows.map((row) => (
            <tr key={rowKey(row)} role="row" id={rowId?.(row)}>
              {columns.map((column) => (
                <td key={column.id} role="cell" data-label={column.label} data-priority={column.priority}
                  data-column={column.id}>
                  {cell(row, column)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

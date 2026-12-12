import { useState } from 'react';
import { ArrowUpDown, ChevronDown, ChevronUp, Search } from '@/components/ui/icons';

interface ReportTable {
  title: string;
  headers: string[];
  rows: string[][];
}

export const headingSelector = 'h1,h2,h3,h4,h5,h6';

// Index only the restricted renderer's output. Code fences and escaped HTML
// stay text, and the data view never needs to interpret markup or URLs.
export function readDocument(root: HTMLElement) {
  const headings: string[] = [];
  const tables: ReportTable[] = [];
  for (const node of root.querySelectorAll<HTMLElement>(`${headingSelector},table`)) {
    if (!(node instanceof HTMLTableElement)) {
      headings.push(node.textContent);
      continue;
    }
    const [headers, ...rows] = Array.from(node.rows, row =>
      Array.from(row.cells, cell => cell.textContent.trim())
    );
    if (!headers || !rows.length) continue;
    tables.push({
      title: headings.at(-1) || headers.join(' / '),
      headers,
      rows,
    });
  }
  return { headings, tables };
}

const control =
  'min-h-10 max-w-full rounded-md border border-sc-fg-subtle/40 bg-sc-bg-elevated px-3 text-sm focus-visible:outline-sc-cyan';

export function ArtifactReport({ tables }: { tables: ReportTable[] }) {
  const [index, setIndex] = useState(0);
  const table = tables[index];
  return (
    <section className="space-y-4 pt-2">
      {tables.length > 1 ? (
        <select
          aria-label="Table"
          className={control}
          value={index}
          onChange={event => setIndex(Number(event.target.value))}
        >
          {tables.map(({ title }, i) => (
            <option key={i} value={i}>
              {i + 1}. {title}
            </option>
          ))}
        </select>
      ) : (
        <h2 className="text-lg font-semibold wrap-anywhere">{table.title}</h2>
      )}
      <TableExplorer key={index} table={table} />
    </section>
  );
}

function magnitude(cell: string) {
  return Number(cell.replace(/%$/, ''));
}

function TableExplorer({ table: { headers, rows } }: { table: ReportTable }) {
  const numeric = headers.map((_, column) =>
    rows.every(row => {
      const cell = row[column];
      return (
        /^[+-]?(?:\d+\.?\d*|\.\d+)%?$/.test(cell) &&
        cell.endsWith('%') === rows[0][column].endsWith('%') &&
        Number.isFinite(magnitude(cell))
      );
    })
  );
  const [metric, setMetric] = useState(() => numeric.findIndex((n, i) => i > 0 && n));
  const [filter, setFilter] = useState('');
  const [sort, setSort] = useState({ column: -1, ascending: true });
  const search = filter.trim().toLowerCase();
  const visible = rows.filter(row => row.some(cell => cell.toLowerCase().includes(search)));
  const { column, ascending } = sort;
  if (column >= 0) {
    visible.sort((a, b) => {
      const order = numeric[column]
        ? magnitude(a[column]) - magnitude(b[column])
        : a[column].localeCompare(b[column], undefined, { numeric: true });
      return ascending ? order : -order;
    });
  }

  return (
    <>
      <div className="flex flex-wrap items-center gap-3">
        <label className="relative min-w-0 flex-1 basis-44">
          <Search className="absolute top-3 left-3 text-sc-fg-muted" width={16} height={16} />
          <input
            type="search"
            aria-label="Filter rows"
            placeholder="Filter rows"
            value={filter}
            onChange={event => setFilter(event.target.value)}
            className={`${control} w-full pl-9`}
          />
        </label>
        {metric >= 0 && (
          <select
            aria-label="Chart column"
            className={control}
            value={metric}
            onChange={event => setMetric(Number(event.target.value))}
          >
            {headers.map((header, i) =>
              i > 0 && numeric[i] ? (
                <option key={i} value={i}>
                  {header || `Column ${i + 1}`}
                </option>
              ) : null
            )}
          </select>
        )}
        <output className="text-sm text-sc-fg-secondary tabular-nums">
          {visible.length} of {rows.length} rows
        </output>
      </div>
      {visible.length === 0 ? (
        <p className="py-4 text-sc-fg-secondary">No matching rows</p>
      ) : (
        <>
          {metric >= 0 && <BarChart rows={visible} metric={metric} label={headers[metric]} />}
          <div className="overflow-x-auto rounded-lg border border-sc-fg-subtle/30">
            <table className="w-full text-left text-sm tabular-nums">
              <thead className="bg-sc-bg-elevated text-sc-cyan">
                <tr>
                  {headers.map((header, i) => {
                    const Icon = column !== i ? ArrowUpDown : ascending ? ChevronUp : ChevronDown;
                    return (
                      <th
                        key={i}
                        scope="col"
                        aria-sort={
                          column !== i ? undefined : ascending ? 'ascending' : 'descending'
                        }
                      >
                        <button
                          type="button"
                          className="flex min-h-11 w-full items-center gap-2 px-3 hover:text-sc-fg-primary"
                          onClick={() =>
                            setSort({ column: i, ascending: column !== i || !ascending })
                          }
                        >
                          {header || `Column ${i + 1}`}
                          <Icon aria-hidden="true" width={14} height={14} />
                        </button>
                      </th>
                    );
                  })}
                </tr>
              </thead>
              <tbody className="divide-y divide-sc-fg-subtle/20 text-sc-fg-secondary">
                {visible.map((row, index) => (
                  <tr key={index} className="hover:bg-sc-bg-highlight">
                    {row.map((cell, i) => (
                      <td key={i} className="px-3 py-2">
                        {cell}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </>
  );
}

function BarChart({ rows, metric, label }: { rows: string[][]; metric: number; label: string }) {
  const values = rows.map(row => magnitude(row[metric]));
  const min = values.reduce((a, b) => Math.min(a, b), 0);
  const max = values.reduce((a, b) => Math.max(a, b), 0);
  // Opposite finite endpoints can overflow when subtracted.
  const scale = Math.max(-min, max) || 1;
  const low = min / scale;
  const high = max / scale;
  const range = high - low || 1;
  return (
    <figure aria-label={label} className="space-y-3 py-3 text-sm">
      {rows.map((row, i) => {
        const value = values[i] / scale;
        return (
          <div key={i} className="grid grid-cols-[25%_1fr_20%] items-center gap-3 wrap-anywhere">
            <span>{row[0]}</span>
            <div className="relative h-3 rounded-sm bg-sc-bg-surface" aria-hidden="true">
              <div
                className={`absolute h-full rounded-sm ${value < 0 ? 'bg-sc-coral' : 'bg-sc-cyan'}`}
                style={{
                  left: `${((Math.min(0, value) - low) / range) * 100}%`,
                  width: `${(Math.abs(value) / range) * 100}%`,
                }}
              />
              {low < 0 && high > 0 && (
                <span
                  className="absolute -inset-y-1 w-px bg-sc-fg-primary"
                  style={{ left: `${(-low / range) * 100}%` }}
                />
              )}
            </div>
            <span className="text-right font-mono">{row[metric]}</span>
          </div>
        );
      })}
    </figure>
  );
}

import { type ComponentProps, useState } from 'react';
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

const CONTROL =
  'min-h-12 max-w-full bg-sc-bg-highlight px-4 text-base font-medium text-sc-fg-primary';

/** The browser's own select, in the page's colors. */
export function Choose({ className = '', ...select }: ComponentProps<'select'>) {
  return (
    <span className={`relative inline-flex max-w-full ${className}`}>
      <select {...select} className={`${CONTROL} w-full appearance-none truncate pr-12`} />
      <ChevronDown
        aria-hidden="true"
        className="pointer-events-none absolute top-1/2 right-4 -translate-y-1/2 text-sc-fg-muted"
        width={18}
        height={18}
      />
    </span>
  );
}

export function ArtifactReport({ tables }: { tables: ReportTable[] }) {
  const [index, setIndex] = useState(0);
  const table = tables[index];
  return (
    <section className="flex flex-col items-start gap-6">
      {tables.length > 1 ? (
        <Choose
          aria-label="Table"
          value={index}
          onChange={event => setIndex(Number(event.target.value))}
        >
          {tables.map(({ title }, i) => (
            <option key={i} value={i}>
              {i + 1}. {title}
            </option>
          ))}
        </Choose>
      ) : (
        <h2 className="text-title wrap-anywhere">{table.title}</h2>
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
      <div className="flex w-full flex-wrap items-center gap-1">
        <label className="relative min-w-0 flex-1 basis-44">
          <Search
            aria-hidden="true"
            className="absolute top-3.5 left-4 text-sc-fg-muted"
            width={20}
            height={20}
          />
          <input
            type="search"
            aria-label="Filter rows"
            placeholder="Filter rows"
            value={filter}
            onChange={event => setFilter(event.target.value)}
            className={`${CONTROL} w-full pl-12`}
          />
        </label>
        {metric >= 0 && (
          <Choose
            aria-label="Chart column"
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
          </Choose>
        )}
        <output className="px-4 text-sc-fg-muted tabular-nums">
          {visible.length} of {rows.length} rows
        </output>
      </div>
      {visible.length === 0 ? (
        <p className="w-full bg-sc-bg-elevated px-6 py-8 text-lg text-sc-fg-muted">
          No matching rows
        </p>
      ) : (
        <>
          {metric >= 0 && <BarChart rows={visible} metric={metric} label={headers[metric]} />}
          <div className="w-full overflow-x-auto">
            <table className="w-full text-left tabular-nums">
              <thead className="bg-sc-bg-surface">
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
                          className="flex min-h-12 w-full items-center gap-2 px-4 font-bold -outline-offset-3 hover:underline"
                          onClick={() =>
                            setSort({ column: i, ascending: column !== i || !ascending })
                          }
                        >
                          {header || `Column ${i + 1}`}
                          <Icon aria-hidden="true" width={16} height={16} />
                        </button>
                      </th>
                    );
                  })}
                </tr>
              </thead>
              <tbody>
                {visible.map((row, index) => (
                  <tr key={index} className="border-t-4 border-sc-bg-dark bg-sc-bg-elevated">
                    {row.map((cell, i) => (
                      <td key={i} className="px-4 py-3">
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
    <figure aria-label={label} className="w-full space-y-1">
      {rows.map((row, i) => {
        const value = values[i] / scale;
        return (
          <div key={i} className="grid grid-cols-[25%_1fr_20%] items-center gap-4 wrap-anywhere">
            <span className="font-semibold">{row[0]}</span>
            <div className="relative h-8 bg-sc-bg-elevated" aria-hidden="true">
              <div
                className={`absolute h-full ${value < 0 ? 'bg-sc-coral' : 'bg-sc-cyan'}`}
                style={{
                  left: `${((Math.min(0, value) - low) / range) * 100}%`,
                  width: `${(Math.abs(value) / range) * 100}%`,
                }}
              />
              {low < 0 && high > 0 && (
                <span
                  className="absolute inset-y-0 w-1 -translate-x-1/2 bg-sc-fg-primary"
                  style={{ left: `${(-low / range) * 100}%` }}
                />
              )}
            </div>
            <span className="text-right text-lg font-bold tabular-nums">{row[metric]}</span>
          </div>
        );
      })}
    </figure>
  );
}

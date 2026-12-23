'use client';

import {
  Bar,
  BarChart,
  CartesianGrid,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import type { TelemetryTrendPoint } from '@/lib/api/admin';

const LATENCY = [
  { key: 'api_p95_ms', name: 'server', color: 'var(--sc-cyan)' },
  { key: 'surreal_p95_ms', name: 'database', color: 'var(--sc-violet)' },
  { key: 'memory_p95_ms', name: 'memory', color: 'var(--sc-orange)' },
  { key: 'llm_p95_ms', name: 'models', color: 'var(--sc-coral)' },
] as const;

const TICK = { fill: 'var(--sc-fg-muted)', fontSize: 14 };
const GRID = <CartesianGrid vertical={false} stroke="var(--sc-bg-surface)" />;
const MARGIN = { left: 0, right: 8, top: 8, bottom: 0 };

function clock(timestamp: string): string {
  return new Date(timestamp).toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit' });
}

interface Reading {
  name?: string | number;
  value?: unknown;
  color?: string;
}

function Readout({
  active,
  payload,
  label,
  unit,
}: {
  active?: boolean;
  payload?: readonly Reading[];
  label?: string | number;
  unit: string;
}) {
  if (!active || !payload?.length) return null;
  return (
    <div className="bg-sc-bg-surface px-4 py-3">
      <p className="text-sc-fg-muted">{clock(String(label))}</p>
      {payload.map(reading => (
        <p key={reading.name} className="flex items-center gap-2 font-semibold">
          <span
            aria-hidden="true"
            className="hex w-2.5 shrink-0"
            style={{ backgroundColor: reading.color }}
          />
          {reading.name}
          <span className="ml-auto pl-4">
            {Number(reading.value).toLocaleString('en-US', { maximumFractionDigits: 1 })}
            {unit}
          </span>
        </p>
      ))}
    </div>
  );
}

interface PerformanceTrendChartProps {
  data: TelemetryTrendPoint[];
  className?: string;
}

/** How long the slowest requests took, and below it how many failed. */
export function PerformanceTrendChart({ data, className = '' }: PerformanceTrendChartProps) {
  if (data.length === 0) {
    return (
      <p className={`bg-sc-bg-elevated px-6 py-8 text-lg text-sc-fg-muted ${className}`}>
        Nothing measured yet. Numbers show up here once the server has handled some requests.
      </p>
    );
  }

  const points = data.map(point => ({ ...point, failed: point.error_rate * 100 }));
  const time = (
    <XAxis
      dataKey="timestamp"
      tickFormatter={clock}
      tick={TICK}
      axisLine={false}
      tickLine={false}
      tickMargin={8}
      height={38}
      minTickGap={48}
      interval="preserveStartEnd"
    />
  );

  return (
    <div className={`flex flex-col gap-1 ${className}`}>
      <figure className="bg-sc-bg-elevated px-5 py-5">
        <figcaption className="mb-4 flex flex-wrap items-baseline gap-x-6 gap-y-1">
          <span className="text-xl font-semibold font-wide">slowest requests</span>
          <span className="flex flex-wrap gap-x-5">
            {LATENCY.map(({ key, name, color }) => (
              <span key={key} className="flex items-center gap-2">
                <span
                  aria-hidden="true"
                  className="hex w-3 shrink-0"
                  style={{ backgroundColor: color }}
                />
                {name}
              </span>
            ))}
          </span>
        </figcaption>
        <ResponsiveContainer width="100%" height={240}>
          <LineChart data={points} margin={MARGIN}>
            {GRID}
            {time}
            <YAxis tick={TICK} axisLine={false} tickLine={false} width={64} unit=" ms" />
            <Tooltip
              cursor={{ stroke: 'var(--sc-fg-muted)', strokeWidth: 2 }}
              content={({ active, payload, label }) => (
                <Readout active={active} payload={payload} label={label} unit=" ms" />
              )}
            />
            {LATENCY.map(({ key, name, color }) => (
              <Line
                key={key}
                type="linear"
                dataKey={key}
                name={name}
                stroke={color}
                strokeWidth={2}
                dot={false}
                activeDot={{ r: 5, fill: color, stroke: 'var(--sc-bg-elevated)', strokeWidth: 2 }}
                isAnimationActive={false}
              />
            ))}
          </LineChart>
        </ResponsiveContainer>
      </figure>
      <figure className="bg-sc-bg-elevated px-5 py-5">
        <figcaption className="mb-4 text-xl font-semibold font-wide">
          requests that failed
        </figcaption>
        <ResponsiveContainer width="100%" height={120}>
          <BarChart data={points} margin={MARGIN}>
            {GRID}
            {time}
            <YAxis
              tick={TICK}
              axisLine={false}
              tickLine={false}
              width={64}
              unit="%"
              domain={[0, (most: number) => Math.max(most, 1)]}
              tickCount={3}
            />
            <Tooltip
              cursor={{ fill: 'var(--sc-bg-surface)' }}
              content={({ active, payload, label }) => (
                <Readout active={active} payload={payload} label={label} unit="%" />
              )}
            />
            <Bar
              dataKey="failed"
              name="failed"
              fill="var(--sc-red)"
              maxBarSize={24}
              isAnimationActive={false}
            />
          </BarChart>
        </ResponsiveContainer>
      </figure>
    </div>
  );
}

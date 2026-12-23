import { parseDay } from '@/components/editable/day';
import { countOf } from '@/components/home/home-format';
import { Tooltip } from '@/components/ui/tooltip';
import type { TimeSeriesPoint } from '@/lib/api/work-items';

function shortDay(date: string): string {
  return parseDay(date).toLocaleDateString('en-US', { month: 'short', day: 'numeric' });
}

/** Tasks finished each day, one flat bar a day. */
export function VelocityBars({ data }: { data: TimeSeriesPoint[] }) {
  const most = Math.max(...data.map(day => day.value), 1);
  if (data.length === 0) return null;

  return (
    <figure className="bg-sc-bg-elevated px-5 pt-5 pb-4">
      <ol className="flex h-36 items-end gap-1 border-b-2 border-sc-bg-surface">
        {data.map(day => (
          <Tooltip
            key={day.date}
            delay={0}
            content={`${countOf(day.value, 'task')} on ${shortDay(day.date)}`}
          >
            <li className="group/day flex h-full flex-1 flex-col items-center justify-end">
              <span className="sr-only">
                {shortDay(day.date)}: {day.value}
              </span>
              {day.value === most && (
                <span aria-hidden="true" className="text-lg leading-snug font-bold">
                  {day.value}
                </span>
              )}
              <span
                aria-hidden="true"
                className="block w-full max-w-6 bg-fill-violet group-hover/day:bg-sc-fg-primary"
                style={{ height: `${(day.value / most) * 78}%` }}
              />
            </li>
          </Tooltip>
        ))}
      </ol>
      <figcaption className="mt-2 flex justify-between text-sc-fg-muted">
        <span>{shortDay(data[0].date)}</span>
        <span>{shortDay(data[data.length - 1].date)}</span>
      </figcaption>
    </figure>
  );
}

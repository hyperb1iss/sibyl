import type { CrawlProgressData } from '@/lib/hooks/sources';
import { crawlProgress, currentPage } from './source-words';

/** How far a crawl has come: a solid bar and a sentence. */
export function CrawlBar({
  progress,
  folder,
  name,
}: {
  progress: CrawlProgressData | undefined;
  folder: boolean;
  name: string;
}) {
  const { sentence, percent } = crawlProgress(progress, folder);
  const page = currentPage(progress);
  return (
    <div>
      {percent !== null && (
        <div
          role="progressbar"
          aria-label={`Reading ${name}`}
          aria-valuenow={Math.round(percent)}
          aria-valuemin={0}
          aria-valuemax={100}
          className="mb-2 h-3 bg-sc-bg-highlight"
        >
          <div className="h-full bg-fill-cyan" style={{ width: `${percent}%` }} />
        </div>
      )}
      <p className="font-semibold">{sentence}</p>
      {page && <p className="truncate text-sc-fg-muted">Now on {page}</p>}
    </div>
  );
}

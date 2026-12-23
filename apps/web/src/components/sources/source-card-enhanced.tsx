'use client';

import { AnimatePresence, motion } from 'motion/react';
import Link from 'next/link';
import { memo, useState } from 'react';
import { ConfirmDialog } from '@/components/ui';
import {
  AlertCircle,
  CheckCircle2,
  Clock,
  ExternalLink,
  FileText,
  Folder,
  Globe,
  Loader2,
  MoreVertical,
  Play,
  RefreshCw,
  StopCircle,
  Trash2,
} from '@/components/ui/icons';
import type { SourceSummary } from '@/lib/api/sources';
import { formatDateTime } from '@/lib/constants/formatting';
import {
  CRAWL_STATUS_CONFIG,
  type CrawlStatusType,
  type SourceTypeValue,
} from '@/lib/constants/sources';

interface SourceCardEnhancedProps {
  source: SourceSummary;
  onCrawl?: (id: string) => void;
  onCancel?: (id: string) => void;
  onDelete?: (id: string) => void;
  onRefresh?: (id: string) => void;
  isCrawling?: boolean;
  progress?: CrawlProgress;
}

export interface CrawlProgress {
  percentage: number;
  pagesProcessed: number;
  documentsCreated: number;
  chunksCreated?: number;
  errorsCount?: number;
  currentUrl?: string;
  status: string;
}

const SOURCE_TYPE_ICONS: Record<SourceTypeValue, React.ReactNode> = {
  website: <Globe width={18} height={18} className="text-sc-violet" />,
  github: <Globe width={18} height={18} className="text-sc-cyan" />,
  local: <Folder width={18} height={18} className="text-sc-yellow" />,
  api_docs: <FileText width={18} height={18} className="text-sc-green" />,
};

export const SourceCardEnhanced = memo(function SourceCardEnhanced({
  source,
  onCrawl,
  onCancel,
  onDelete,
  onRefresh,
  isCrawling,
  progress,
}: SourceCardEnhancedProps) {
  const [showMenu, setShowMenu] = useState(false);
  const [showDeleteConfirm, setShowDeleteConfirm] = useState(false);

  const crawlStatus = (source.metadata.crawl_status as CrawlStatusType) || 'pending';
  const sourceType = (source.metadata.source_type as SourceTypeValue) || 'website';
  const documentCount = (source.metadata.document_count as number) || 0;
  const totalTokens = (source.metadata.total_tokens as number) || 0;
  const lastCrawled = source.metadata.last_crawled as string | undefined;
  const url = (source.metadata.url as string) || '';
  const tags = (source.metadata.tags as string[]) || [];
  const crawlError = source.metadata.crawl_error as string | undefined;

  const statusConfig = CRAWL_STATUS_CONFIG[crawlStatus];
  const isActive = crawlStatus === 'in_progress' || isCrawling;

  // Extract domain from URL
  const getDomain = (urlString: string) => {
    try {
      return new URL(urlString).hostname;
    } catch {
      return urlString;
    }
  };

  // Format token count
  const formatTokens = (tokens: number) => {
    if (tokens >= 1000000) return `${(tokens / 1000000).toFixed(1)}M`;
    if (tokens >= 1000) return `${(tokens / 1000).toFixed(1)}K`;
    return tokens.toString();
  };

  return (
    <motion.div
      layout
      initial={{ opacity: 0, y: 20 }}
      animate={{ opacity: 1, y: 0 }}
      exit={{ opacity: 0, scale: 0.95 }}
      className={`group relative bg-sc-bg-elevated rounded-xl transition-colors duration-200 ${
        isActive
          ? ''
          : crawlStatus === 'failed'
            ? 'hover:bg-sc-bg-surface'
            : 'hover:bg-sc-bg-surface'
      }`}
    >
      {/* Progress bar overlay for active crawls */}
      {isActive && progress && (
        <div className="absolute top-0 left-0 right-0 h-1 bg-sc-bg-dark overflow-hidden">
          <motion.div
            initial={{ width: 0 }}
            animate={{ width: `${progress.percentage}%` }}
            transition={{ duration: 0.3 }}
            className="h-full bg-fill-violet text-fill-ink"
          />
        </div>
      )}

      <div className="p-5">
        {/* Header Row */}
        <div className="flex items-start justify-between gap-3 mb-4">
          <div className="flex items-start gap-3 min-w-0 flex-1">
            {/* Source Type Icon */}
            <div
              className={`shrink-0 w-10 h-10 rounded-xl flex items-center justify-center ${
                isActive ? 'bg-sc-bg-highlight animate-pulse' : 'bg-sc-bg-dark'
              }`}
            >
              {isActive ? (
                <Loader2 width={18} height={18} className="text-sc-violet animate-spin" />
              ) : (
                SOURCE_TYPE_ICONS[sourceType]
              )}
            </div>

            {/* Title & URL */}
            <div className="min-w-0 flex-1">
              <h3 className="text-base font-semibold text-sc-fg-primary truncate group-hover:text-sc-fg-primary transition-colors">
                {source.name}
              </h3>
              {sourceType === 'local' ? (
                <span className="inline-flex items-center gap-1.5 text-xs text-sc-fg-subtle truncate max-w-full">
                  <Folder width={12} height={12} className="text-sc-yellow shrink-0" />
                  <span className="font-mono truncate">{url.replace('file://', '')}</span>
                </span>
              ) : (
                <a
                  href={url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="inline-flex items-center gap-1 text-xs text-sc-fg-subtle hover:text-sc-cyan transition-colors truncate max-w-full"
                  onClick={e => e.stopPropagation()}
                >
                  {getDomain(url)}
                  <ExternalLink width={10} height={10} />
                </a>
              )}
            </div>
          </div>

          {/* Status Badge */}
          <div
            className={`shrink-0 flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs font-medium ${statusConfig.bgClass}`}
          >
            {isActive ? (
              <Loader2 width={12} height={12} className="animate-spin" />
            ) : crawlStatus === 'completed' ? (
              <CheckCircle2 width={12} height={12} />
            ) : crawlStatus === 'failed' ? (
              <AlertCircle width={12} height={12} />
            ) : (
              <Clock width={12} height={12} />
            )}
            {isActive
              ? sourceType === 'local'
                ? 'Syncing...'
                : 'Crawling...'
              : statusConfig.label}
          </div>
        </div>

        {/* Description */}
        {source.description && (
          <p className="text-sm text-sc-fg-muted line-clamp-2 mb-4">{source.description}</p>
        )}

        {/* Active Crawl Progress */}
        <AnimatePresence>
          {isActive && progress && (
            <motion.div
              initial={{ height: 0, opacity: 0 }}
              animate={{ height: 'auto', opacity: 1 }}
              exit={{ height: 0, opacity: 0 }}
              className="mb-4 overflow-hidden"
            >
              <div className="bg-sc-bg-dark rounded-xl p-3 space-y-2">
                <div className="flex justify-between text-xs">
                  <span className="text-sc-fg-muted">{progress.status}</span>
                  <span className="text-sc-violet font-medium">{progress.percentage}%</span>
                </div>
                {progress.currentUrl && (
                  <div className="bg-sc-bg-base rounded-lg p-2 mb-2">
                    <p className="text-xs text-sc-fg-subtle mb-0.5">Processing</p>
                    <p className="text-xs text-sc-cyan truncate font-mono">
                      {(() => {
                        try {
                          const url = new URL(progress.currentUrl);
                          return url.pathname || '/';
                        } catch {
                          return progress.currentUrl;
                        }
                      })()}
                    </p>
                  </div>
                )}
                <div className="grid grid-cols-4 gap-2 pt-1">
                  <div className="text-center">
                    <p className="text-lg font-bold text-sc-cyan">{progress.pagesProcessed}</p>
                    <p className="text-xs text-sc-fg-subtle">Pages</p>
                  </div>
                  <div className="text-center">
                    <p className="text-lg font-bold text-sc-green">{progress.documentsCreated}</p>
                    <p className="text-xs text-sc-fg-subtle">Docs</p>
                  </div>
                  <div className="text-center">
                    <p className="text-lg font-bold text-sc-coral">{progress.chunksCreated ?? 0}</p>
                    <p className="text-xs text-sc-fg-subtle">Chunks</p>
                  </div>
                  <div className="text-center">
                    <p
                      className={`text-lg font-bold ${(progress.errorsCount ?? 0) > 0 ? 'text-sc-red' : 'text-sc-fg-muted'}`}
                    >
                      {progress.errorsCount ?? 0}
                    </p>
                    <p className="text-xs text-sc-fg-subtle">Errors</p>
                  </div>
                </div>
              </div>
            </motion.div>
          )}
        </AnimatePresence>

        {/* Error Message */}
        {crawlStatus === 'failed' && crawlError && (
          <div className="mb-4 p-3 bg-sc-bg-highlight rounded-xl">
            <p className="text-xs text-sc-red line-clamp-2">{crawlError}</p>
          </div>
        )}

        {/* Stats Row */}
        <div className="flex items-center gap-4 text-xs text-sc-fg-subtle mb-4">
          <div className="flex items-center gap-1.5 px-2 py-1 bg-sc-bg-dark rounded-lg">
            <FileText width={12} height={12} className="text-sc-cyan" />
            <span className="font-medium text-sc-fg-muted">{documentCount}</span>
            <span>docs</span>
          </div>
          {totalTokens > 0 && (
            <div className="flex items-center gap-1.5 px-2 py-1 bg-sc-bg-dark rounded-lg">
              <span className="font-medium text-sc-fg-muted">{formatTokens(totalTokens)}</span>
              <span>tokens</span>
            </div>
          )}
          {lastCrawled && (
            <div className="flex items-center gap-1.5 text-sc-fg-subtle">
              <Clock width={12} height={12} />
              <span>{formatDateTime(lastCrawled)}</span>
            </div>
          )}
        </div>

        {/* Tags */}
        {tags.length > 0 && (
          <div className="flex flex-wrap gap-1.5 mb-4">
            {tags.slice(0, 4).map(tag => (
              <span
                key={tag}
                className="px-2 py-0.5 text-xs font-medium bg-fill-magenta text-fill-ink"
              >
                {tag}
              </span>
            ))}
            {tags.length > 4 && (
              <span className="px-2 py-0.5 text-xs bg-sc-bg-dark text-sc-fg-subtle">
                +{tags.length - 4}
              </span>
            )}
          </div>
        )}

        {/* Actions */}
        <div className="flex items-center gap-2">
          {/* Primary Action - Crawl or Cancel */}
          {isActive ? (
            <button
              type="button"
              onClick={() => onCancel?.(source.id)}
              aria-label={`Cancel ${sourceType === 'local' ? 'sync' : 'crawl'} for ${source.name}`}
              className="flex-1 flex items-center justify-center gap-2 px-4 py-2.5 rounded-xl text-sm font-medium bg-fill-red text-fill-ink transition-colors duration-200"
            >
              <StopCircle width={14} height={14} />
              Cancel
            </button>
          ) : (
            <button
              type="button"
              onClick={() => onCrawl?.(source.id)}
              aria-label={`${crawlStatus === 'completed' ? 'Re-crawl' : 'Crawl'} ${source.name}`}
              className={`flex-1 flex items-center justify-center gap-2 px-4 py-2.5 rounded-xl text-sm font-medium transition-colors duration-200 ${
                crawlStatus === 'completed'
                  ? 'bg-sc-bg-highlight text-sc-fg-primary hover:bg-sc-bg-surface hover:text-sc-fg-primary'
                  : 'bg-fill-magenta hover:bg-fill-magenta-bright text-fill-ink'
              }`}
            >
              {crawlStatus === 'completed' ? (
                <>
                  <RefreshCw width={14} height={14} />
                  {sourceType === 'local' ? 'Re-sync' : 'Re-crawl'}
                </>
              ) : (
                <>
                  <Play width={14} height={14} />
                  {sourceType === 'local' ? 'Sync' : 'Start Crawl'}
                </>
              )}
            </button>
          )}

          {/* View Button */}
          <Link
            href={`/sources/${source.id}`}
            aria-label={`View ${source.name}`}
            className="px-4 py-2.5 rounded-xl text-sm font-medium bg-sc-bg-highlight text-sc-fg-muted hover:text-sc-cyan hover:bg-sc-bg-surface transition-colors duration-200"
          >
            View
          </Link>

          {/* More Actions */}
          <div className="relative">
            <button
              type="button"
              onClick={() => setShowMenu(!showMenu)}
              aria-label={`More actions for ${source.name}`}
              aria-haspopup="menu"
              aria-expanded={showMenu}
              className="p-2.5 rounded-xl text-sc-fg-subtle hover:text-sc-fg-primary hover:bg-sc-bg-surface transition-colors duration-200"
            >
              <MoreVertical width={16} height={16} />
            </button>

            <AnimatePresence>
              {showMenu && (
                <>
                  {/* Backdrop */}
                  <button
                    type="button"
                    aria-label="Close menu"
                    className="fixed inset-0 z-10 cursor-default"
                    onClick={() => setShowMenu(false)}
                    onKeyDown={e => e.key === 'Escape' && setShowMenu(false)}
                  />

                  {/* Menu - opens upward to avoid card overflow clipping */}
                  <motion.div
                    initial={{ opacity: 0, scale: 0.95, y: 4 }}
                    animate={{ opacity: 1, scale: 1, y: 0 }}
                    exit={{ opacity: 0, scale: 0.95, y: 4 }}
                    className="absolute right-0 bottom-full mb-1 z-20 w-40 bg-sc-bg-elevated rounded-xl overflow-hidden"
                  >
                    {onRefresh && (
                      <button
                        type="button"
                        onClick={() => {
                          onRefresh(source.id);
                          setShowMenu(false);
                        }}
                        className="w-full flex items-center gap-2 px-3 py-2 text-sm text-sc-fg-muted hover:text-sc-fg-primary hover:bg-sc-bg-surface transition-colors duration-200"
                      >
                        <RefreshCw width={14} height={14} />
                        Refresh
                      </button>
                    )}
                    {onDelete && (
                      <button
                        type="button"
                        onClick={() => {
                          setShowDeleteConfirm(true);
                          setShowMenu(false);
                        }}
                        className="w-full flex items-center gap-2 px-3 py-2 text-sm text-sc-red hover:bg-sc-bg-surface transition-colors duration-200"
                      >
                        <Trash2 width={14} height={14} />
                        Delete
                      </button>
                    )}
                  </motion.div>
                </>
              )}
            </AnimatePresence>
          </div>
        </div>
      </div>

      {/* Delete Confirmation */}
      <ConfirmDialog
        open={showDeleteConfirm}
        onOpenChange={setShowDeleteConfirm}
        title={`Delete "${source.name}"?`}
        description={`This will remove all ${documentCount} document${documentCount === 1 ? '' : 's'} and cannot be undone.`}
        confirmLabel="Delete"
        variant="danger"
        onConfirm={() => {
          onDelete?.(source.id);
          setShowDeleteConfirm(false);
        }}
      />
    </motion.div>
  );
});

export function SourceCardSkeleton() {
  return (
    <div className="bg-sc-bg-elevated rounded-xl p-5 animate-pulse">
      <div className="flex items-start gap-3 mb-4">
        <div className="w-10 h-10 rounded-xl bg-sc-fg-subtle/10" />
        <div className="flex-1">
          <div className="h-5 bg-sc-fg-subtle/10 rounded w-3/4 mb-2" />
          <div className="h-3 bg-sc-fg-subtle/10 rounded w-1/2" />
        </div>
        <div className="h-6 w-20 bg-sc-fg-subtle/10 rounded-lg" />
      </div>
      <div className="h-4 bg-sc-fg-subtle/10 rounded w-full mb-4" />
      <div className="flex gap-3 mb-4">
        <div className="h-6 w-20 bg-sc-fg-subtle/10 rounded-lg" />
        <div className="h-6 w-24 bg-sc-fg-subtle/10 rounded-lg" />
      </div>
      <div className="flex gap-2">
        <div className="h-10 flex-1 bg-sc-fg-subtle/10 rounded-xl" />
        <div className="h-10 w-16 bg-sc-fg-subtle/10 rounded-xl" />
        <div className="h-10 w-10 bg-sc-fg-subtle/10 rounded-xl" />
      </div>
    </div>
  );
}

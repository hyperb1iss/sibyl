'use client';

import type { RelatedEntitySummary } from '@/lib/api';
import { EntityDetailPanel } from './entity-detail-panel';

interface GraphEntityDetailsProps {
  entityId: string;
  /** Whether the map holds the memory, and so already knows its connections. */
  inGraph: boolean;
  isMobile: boolean;
  onClose: () => void;
  onSelect: (entityId: string) => void;
  relatedEntities: RelatedEntitySummary[];
}

export function GraphEntityDetails({
  entityId,
  inGraph,
  isMobile,
  onClose,
  onSelect,
  relatedEntities,
}: GraphEntityDetailsProps) {
  const panel = (
    <EntityDetailPanel
      key={entityId}
      entityId={entityId}
      onClose={onClose}
      onSelect={onSelect}
      {...(isMobile ? { variant: 'sheet' as const } : {})}
      {...(inGraph ? { queryMode: 'graph' as const, relatedEntities } : {})}
    />
  );

  if (!isMobile) return <div className="hidden min-h-0 shrink-0 md:block">{panel}</div>;

  return (
    <div className="fixed inset-0 z-50 md:hidden">
      <button
        type="button"
        className="absolute inset-0 cursor-default"
        onClick={onClose}
        onKeyDown={event => event.key === 'Escape' && onClose()}
        aria-label="Close panel"
      />
      <div className="absolute inset-x-0 bottom-0 bg-sc-bg-dark pt-1">{panel}</div>
    </div>
  );
}

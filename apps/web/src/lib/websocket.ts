/**
 * WebSocket client for realtime updates from Sibyl backend.
 */

import { env } from 'next-dynenv';
import type { SourceImportStatusResponse } from './api/memory';

// =============================================================================
// Event Payload Types (Discriminated Unions)
// =============================================================================

/** Entity mutation event payloads */
export interface EntityEventPayload {
  id: string;
  entity_type?: string;
  action?: string;
  status?: string;
  revision?: number;
  /** Names of the fields that changed, never what they hold. */
  fields?: string[];
}

/** Connection status payload */
export interface ConnectionStatusPayload {
  status: ConnectionStatus;
}

/** A crawl or a sync of this source started or ended */
export interface CrawlSourcePayload {
  source_id: string;
}

export interface CrawlProgressPayload {
  source_id: string;
  pages_crawled?: number;
  max_pages?: number;
  current_url?: string;
  percentage?: number;
  documents_crawled?: number;
  documents_stored?: number;
  chunks_created?: number;
  chunks_added?: number;
  errors?: number;
}

/** Permission changed payload */
export interface PermissionChangedPayload {
  user_id: string;
  change_type: 'org_member_added' | 'org_role_changed' | 'org_member_removed';
  org_role?: string;
}

export interface NoteEventPayload {
  id: string;
  task_id: string;
  op_id?: string;
  author_type?: string;
}

export interface BackupEventPayload {
  backup_id: string;
  organization_id?: string;
  job_id?: string;
}

export interface GraphUpdatedPayload {
  chunks_processed?: number;
  new_entities_created?: number;
}

export interface RawCaptureChangedPayload {
  organization_id: string;
  raw_memory_ids: string[];
  promotion_job_id?: string | null;
  rows_seen?: number;
  previous_versionstamp?: number;
  next_versionstamp?: number;
}

/**
 * A sibylnet post was stored. Carries where it landed, never what it says:
 * the page refetches the body over REST, under the reader's own access.
 */
export interface NetMessagePostedPayload {
  organization_id: string;
  channel: string;
  /** Empty for a threadless message. */
  thread: string;
  message_id: string;
}

/** How far an import has got. What it reads and what went wrong come with the full status. */
export type SourceImportEventPayload = Pick<
  SourceImportStatusResponse,
  'import_id' | 'status' | 'progress' | 'created_at' | 'updated_at' | 'completed_at'
>;

export interface WebSocketErrorPayload {
  message: string;
}

export interface WebSocketSubscribedPayload {
  topics: string[];
}

/** Map event types to their payload types */
export interface WebSocketEventPayloadMap {
  entity_created: EntityEventPayload;
  entity_updated: EntityEventPayload;
  entity_deleted: EntityEventPayload;
  entity_pending: EntityEventPayload;
  search_complete: Record<string, unknown>;
  crawl_started: CrawlSourcePayload;
  crawl_progress: CrawlProgressPayload;
  crawl_complete: CrawlSourcePayload;
  crawl_sync_complete: CrawlSourcePayload;
  health_update: Record<string, unknown>;
  heartbeat: Record<string, unknown>;
  connection_status: ConnectionStatusPayload;
  /** The server closed the socket because its session or membership has ended. */
  access_refused: Record<string, never>;
  permission_changed: PermissionChangedPayload;
  note_pending: NoteEventPayload;
  note_created: NoteEventPayload;
  backup_started: BackupEventPayload;
  backup_complete: BackupEventPayload;
  backup_failed: BackupEventPayload;
  graph_updated: GraphUpdatedPayload;
  question_answered: Record<string, unknown>;
  source_import_updated: SourceImportEventPayload;
  raw_capture_changed: RawCaptureChangedPayload;
  net_message_posted: NetMessagePostedPayload;
  pong: Record<string, unknown>;
  subscribed: WebSocketSubscribedPayload;
  error: WebSocketErrorPayload;
}

export type WebSocketEventType = keyof WebSocketEventPayloadMap;

export const WEBSOCKET_BROADCAST_EVENT_TYPES = [
  'entity_created',
  'entity_updated',
  'entity_deleted',
  'entity_pending',
  'search_complete',
  'crawl_started',
  'crawl_progress',
  'crawl_complete',
  'crawl_sync_complete',
  'health_update',
  'permission_changed',
  'note_pending',
  'note_created',
  'backup_started',
  'backup_complete',
  'backup_failed',
  'graph_updated',
  'question_answered',
  'source_import_updated',
  'raw_capture_changed',
  'net_message_posted',
] as const satisfies readonly WebSocketEventType[];

export const WEBSOCKET_EVENT_TYPES = [
  ...WEBSOCKET_BROADCAST_EVENT_TYPES,
  'heartbeat',
  'connection_status',
  'access_refused',
  'pong',
  'subscribed',
  'error',
] as const satisfies readonly WebSocketEventType[];

/** The close code for a socket whose session or membership has ended. */
const CLOSE_ACCESS_REFUSED = 1008;

const WEBSOCKET_EVENT_TYPE_SET = new Set<string>(WEBSOCKET_EVENT_TYPES);
const WEBSOCKET_BROADCAST_EVENT_TYPE_SET = new Set<string>(WEBSOCKET_BROADCAST_EVENT_TYPES);

export function isWebSocketEventType(event: string): event is WebSocketEventType {
  return WEBSOCKET_EVENT_TYPE_SET.has(event);
}

export interface WebSocketMessage<T extends WebSocketEventType = WebSocketEventType> {
  event: T;
  data: WebSocketEventPayloadMap[T];
  timestamp: string;
}

export type ConnectionStatus = 'connecting' | 'connected' | 'disconnected' | 'reconnecting';

/** Type-safe event handler */
type EventHandler<T extends WebSocketEventType = WebSocketEventType> = (
  data: WebSocketEventPayloadMap[T]
) => void;

class WebSocketClient {
  private ws: WebSocket | null = null;
  // Store handlers with loose typing internally; type safety enforced by on() signature
  private handlers: Map<WebSocketEventType, Set<EventHandler<WebSocketEventType>>> = new Map();
  private reconnectAttempts = 0;
  private maxReconnectAttempts = 10;
  private reconnectDelay = 1000;
  private _status: ConnectionStatus = 'disconnected';
  private statusDebounceTimer: ReturnType<typeof setTimeout> | null = null;
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private pendingStatus: ConnectionStatus | null = null;
  private readonly STATUS_DEBOUNCE_MS = 100;

  get status(): ConnectionStatus {
    return this._status;
  }

  private getWebSocketUrl(): string {
    // Check for explicit WS URL first
    const wsUrl = env('NEXT_PUBLIC_WS_URL');
    if (wsUrl) {
      return wsUrl;
    }

    // Check for API URL and derive WS URL from it
    const apiUrl = env('NEXT_PUBLIC_API_URL');
    if (apiUrl) {
      const url = new URL(apiUrl);
      const wsProtocol = url.protocol === 'https:' ? 'wss:' : 'ws:';
      return `${wsProtocol}//${url.host}/api/ws`;
    }

    // Development default: connect directly to backend
    if (typeof window !== 'undefined' && window.location.hostname === 'localhost') {
      return 'ws://localhost:3334/api/ws';
    }

    // Fallback: derive from current location (production)
    const protocol =
      typeof window !== 'undefined' && window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const host = typeof window !== 'undefined' ? window.location.host : 'localhost:3334';
    return `${protocol}//${host}/api/ws`;
  }

  private setStatus(status: ConnectionStatus): void {
    // Skip if status hasn't changed
    if (this._status === status) return;

    this._status = status;

    // Debounce status dispatches to prevent UI flickering
    // "connected" is dispatched immediately; others are debounced
    if (status === 'connected') {
      // Clear any pending debounce and dispatch immediately
      if (this.statusDebounceTimer) {
        clearTimeout(this.statusDebounceTimer);
        this.statusDebounceTimer = null;
        this.pendingStatus = null;
      }
      this.dispatch('connection_status', { status });
    } else {
      this.pendingStatus = status;
      if (!this.statusDebounceTimer) {
        this.statusDebounceTimer = setTimeout(() => {
          if (this.pendingStatus) {
            this.dispatch('connection_status', { status: this.pendingStatus });
          }
          this.statusDebounceTimer = null;
          this.pendingStatus = null;
        }, this.STATUS_DEBOUNCE_MS);
      }
    }
  }

  connect(): void {
    if (this.ws?.readyState === WebSocket.OPEN) return;

    this.setStatus('connecting');

    // Connect directly to backend WS endpoint, not through Next.js rewrites
    // In development: ws://localhost:3334/api/ws
    // In production: Use NEXT_PUBLIC_WS_URL or derive from API URL
    const wsUrl = this.getWebSocketUrl();
    this.ws = new WebSocket(wsUrl);

    this.ws.onopen = () => {
      this.setStatus('connected');
      this.syncSubscriptions();
    };

    this.ws.onmessage = event => {
      // Only a message shows that the server took this socket: it opens one it
      // refuses too, and closes it again. Counting that would retry forever.
      this.reconnectAttempts = 0;
      try {
        const message = JSON.parse(event.data) as {
          event?: unknown;
          data?: unknown;
          timestamp?: unknown;
        };
        if (typeof message.event !== 'string' || !isWebSocketEventType(message.event)) {
          console.warn('[Sibyl WS] Ignoring unknown event:', message.event);
          return;
        }

        // Respond to server heartbeat to keep connection alive
        if (message.event === 'heartbeat') {
          this.send('pong');
          return;
        }

        this.dispatch(
          message.event,
          message.data as WebSocketEventPayloadMap[typeof message.event]
        );
      } catch (e) {
        console.error('[Sibyl WS] Failed to parse message:', e);
      }
    };

    this.ws.onclose = event => {
      this.setStatus('disconnected');
      if (event.code === CLOSE_ACCESS_REFUSED) this.dispatch('access_refused', {});
      this.attemptReconnect();
    };

    this.ws.onerror = () => {
      // WebSocket errors don't expose details (browser security).
      // onclose handles reconnection - no need to log here.
    };
  }

  disconnect(): void {
    // Clear reconnect timer to prevent zombie reconnections
    if (this.reconnectTimer) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }

    // Clear status debounce timer
    if (this.statusDebounceTimer) {
      clearTimeout(this.statusDebounceTimer);
      this.statusDebounceTimer = null;
      this.pendingStatus = null;
    }

    if (this.ws) {
      this.ws.close();
      this.ws = null;
    }
  }

  /** Full cleanup - clears all timers and handlers */
  destroy(): void {
    this.disconnect();
    this.handlers.clear();
    this.reconnectAttempts = 0;
  }

  private attemptReconnect(): void {
    if (this.reconnectAttempts >= this.maxReconnectAttempts) {
      // Not an error - just stop trying. UI shows offline state.
      return;
    }

    this.reconnectAttempts++;
    const delay = Math.min(this.reconnectDelay * 2 ** (this.reconnectAttempts - 1), 30000);
    this.setStatus('reconnecting');

    // Store timer ID so it can be cleared on disconnect()
    this.reconnectTimer = setTimeout(() => {
      this.reconnectTimer = null;
      this.connect();
    }, delay);
  }

  /** Subscribe to a typed WebSocket event */
  on<T extends WebSocketEventType>(event: T, handler: EventHandler<T>): () => void {
    let handlers = this.handlers.get(event);
    if (!handlers) {
      handlers = new Set();
      this.handlers.set(event, handlers);
    }
    // Cast needed due to Map's loose internal typing
    handlers.add(handler as EventHandler<WebSocketEventType>);
    this.syncSubscriptions();

    // Return unsubscribe function
    return () => this.off(event, handler);
  }

  off<T extends WebSocketEventType>(event: T, handler: EventHandler<T>): void {
    const handlers = this.handlers.get(event);
    handlers?.delete(handler as EventHandler<WebSocketEventType>);
    // Clean up empty Sets to prevent Map accumulation
    if (handlers?.size === 0) {
      this.handlers.delete(event);
    }
    this.syncSubscriptions();
  }

  private subscriptionTopics(): WebSocketEventType[] {
    return [...this.handlers.keys()]
      .filter(event => WEBSOCKET_BROADCAST_EVENT_TYPE_SET.has(event))
      .sort();
  }

  private syncSubscriptions(): void {
    const topics = this.subscriptionTopics();
    if (topics.length > 0) {
      this.send('subscribe', { topics });
    }
  }

  private dispatch<T extends WebSocketEventType>(
    event: T,
    data: WebSocketEventPayloadMap[T]
  ): void {
    this.handlers.get(event)?.forEach(handler => {
      try {
        handler(data);
      } catch (e) {
        console.error(`[Sibyl WS] Handler error for ${event}:`, e);
      }
    });
  }

  send(type: string, data: Record<string, unknown> = {}): void {
    if (this.ws?.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify({ type, ...data }));
    }
  }

  ping(): void {
    this.send('ping');
  }
}

// Singleton instance
export const wsClient = new WebSocketClient();

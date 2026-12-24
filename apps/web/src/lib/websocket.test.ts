import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  isWebSocketEventType,
  WEBSOCKET_BROADCAST_EVENT_TYPES,
  WEBSOCKET_EVENT_TYPES,
  wsClient,
} from './websocket';

class MockWebSocket {
  static instances: MockWebSocket[] = [];
  static OPEN = 1;

  readyState = MockWebSocket.OPEN;
  send = vi.fn();
  close = vi.fn();
  onopen: (() => void) | null = null;
  onmessage: ((event: { data: string }) => void) | null = null;
  onclose: ((event: { code: number }) => void) | null = null;
  onerror: (() => void) | null = null;

  constructor(readonly url: string) {
    MockWebSocket.instances.push(this);
  }
}

describe('websocket event contract', () => {
  afterEach(() => {
    wsClient.destroy();
    MockWebSocket.instances = [];
    vi.unstubAllGlobals();
  });

  it('covers backend-published events', () => {
    expect(WEBSOCKET_EVENT_TYPES).toEqual(
      expect.arrayContaining([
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
      ])
    );
  });

  it('accepts known events and rejects unknown events', () => {
    expect(isWebSocketEventType('backup_complete')).toBe(true);
    expect(isWebSocketEventType('source_import_updated')).toBe(true);
    expect(isWebSocketEventType('raw_capture_changed')).toBe(true);
    expect(isWebSocketEventType('surprise')).toBe(false);
  });

  it('tracks backend broadcast events separately from local client events', () => {
    expect(WEBSOCKET_BROADCAST_EVENT_TYPES).toContain('raw_capture_changed');
    expect(WEBSOCKET_BROADCAST_EVENT_TYPES).toContain('net_message_posted');
    expect(WEBSOCKET_BROADCAST_EVENT_TYPES).not.toContain('connection_status');
    expect(WEBSOCKET_BROADCAST_EVENT_TYPES).not.toContain('subscribed');
  });

  it('subscribes current broadcast handlers when the socket opens', () => {
    vi.stubGlobal('WebSocket', MockWebSocket);

    wsClient.on('connection_status', vi.fn());
    wsClient.on('raw_capture_changed', vi.fn());
    wsClient.connect();

    const socket = MockWebSocket.instances[0];
    socket.onopen?.();

    expect(socket.send).toHaveBeenCalledWith(
      JSON.stringify({ type: 'subscribe', topics: ['raw_capture_changed'] })
    );
  });

  it('syncs subscription topics when broadcast handlers change', () => {
    vi.stubGlobal('WebSocket', MockWebSocket);
    wsClient.connect();
    const socket = MockWebSocket.instances[0];
    socket.onopen?.();

    const unsubscribeRaw = wsClient.on('raw_capture_changed', vi.fn());
    wsClient.on('entity_updated', vi.fn());

    expect(socket.send).toHaveBeenLastCalledWith(
      JSON.stringify({
        type: 'subscribe',
        topics: ['entity_updated', 'raw_capture_changed'],
      })
    );

    unsubscribeRaw();

    expect(socket.send).toHaveBeenLastCalledWith(
      JSON.stringify({ type: 'subscribe', topics: ['entity_updated'] })
    );
  });

  it('says so when the server refuses the socket, and not when the network drops it', () => {
    vi.stubGlobal('WebSocket', MockWebSocket);
    const refused = vi.fn();
    wsClient.on('access_refused', refused);
    wsClient.connect();

    MockWebSocket.instances[0].onclose?.({ code: 1006 });
    expect(refused).not.toHaveBeenCalled();

    MockWebSocket.instances[0].onclose?.({ code: 1008 });
    expect(refused).toHaveBeenCalledOnce();
  });

  it('asks a server that opens every socket only to refuse it less and less often', () => {
    vi.useFakeTimers();
    vi.stubGlobal('WebSocket', MockWebSocket);
    const refuse = (socket: MockWebSocket) => {
      socket.onopen?.();
      socket.readyState = 3;
      socket.onclose?.({ code: 1008 });
    };
    wsClient.connect();

    for (let second = 0; second < 3600; second++) {
      const latest = MockWebSocket.instances.at(-1);
      if (latest?.readyState === MockWebSocket.OPEN) refuse(latest);
      vi.advanceTimersByTime(1000);
    }

    // Once a second at first, then twice a minute for as long as the page is open.
    expect(MockWebSocket.instances.length).toBeGreaterThan(50);
    expect(MockWebSocket.instances.length).toBeLessThan(130);
    vi.useRealTimers();
  });

  it('starts counting again once a socket is served', () => {
    vi.useFakeTimers();
    vi.stubGlobal('WebSocket', MockWebSocket);
    wsClient.connect();

    for (let drop = 0; drop < 15; drop++) {
      const socket = MockWebSocket.instances.at(-1);
      socket?.onopen?.();
      socket?.onmessage?.({ data: JSON.stringify({ event: 'heartbeat', data: {} }) });
      if (socket) socket.readyState = 3;
      socket?.onclose?.({ code: 1006 });
      vi.advanceTimersByTime(1000);
    }

    expect(MockWebSocket.instances).toHaveLength(16);
    vi.useRealTimers();
  });
});

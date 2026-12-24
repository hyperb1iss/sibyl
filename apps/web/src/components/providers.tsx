'use client';

import {
  keepPreviousData,
  MutationCache,
  QueryClient,
  QueryClientProvider,
} from '@tanstack/react-query';
import { MotionConfig } from 'motion/react';
import { usePathname } from 'next/navigation';
import { type ReactNode, Suspense, useEffect, useState } from 'react';
import { toast } from 'sonner';
import { ThemedToaster } from '@/components/ui/themed-toaster';
import { failureReason } from '@/lib/api/failure-reason';
import { printConsoleGreeting } from '@/lib/console-greeting';
import { useMe } from '@/lib/hooks/auth';
import { useRealtimeUpdates } from '@/lib/hooks/realtime';
import { ProjectContextProvider } from '@/lib/project-context';
import { isPublicRoutePath } from '@/lib/public-routes';
import { ThemeProvider } from '@/lib/theme';

function RealtimeProvider({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const isPublicRoute = isPublicRoutePath(pathname);
  const { data: me } = useMe({ enabled: !isPublicRoute });
  // Go by the last answer. A failed refetch says nothing about who is signed in,
  // and a session that has ended leaves for the login page by itself.
  const isAuthenticated = isPublicRoute ? false : me ? !!me.user : undefined;
  useRealtimeUpdates(isAuthenticated);
  return <>{children}</>;
}

/** What the server did as asked, and still wants somebody to know, such as who can't open a task. */
function warningsIn(saved: unknown): string[] {
  const { warnings } = (saved ?? {}) as { warnings?: unknown };
  return Array.isArray(warnings) ? warnings.filter(line => typeof line === 'string') : [];
}

export function Providers({ children }: { children: ReactNode }) {
  const [queryClient] = useState(
    () =>
      new QueryClient({
        mutationCache: new MutationCache({
          onSuccess: saved => {
            for (const warning of warningsIn(saved)) toast.warning(warning, { duration: 12_000 });
          },
          onError: (error: Error) => {
            toast.error(failureReason(error, 'Something went wrong. Try again.'));
          },
        }),
        defaultOptions: {
          queries: {
            staleTime: 60 * 1000, // 1 minute
            gcTime: 5 * 60 * 1000, // 5 minutes
            retry: 1,
            // Stale-while-revalidate: don't tear down the UI when the user
            // tabs back in or reconnects. Realtime/websocket invalidation
            // is the primary freshness signal; window-focus refetch causes
            // visible reload churn on every tab switch.
            refetchOnWindowFocus: false,
            refetchOnReconnect: false,
            // Keep showing previous data while a refetch is in flight so
            // the page doesn't flash a skeleton on background updates or
            // when a query key changes (e.g. selected project, filter).
            placeholderData: keepPreviousData,
          },
        },
      })
  );

  useEffect(() => {
    printConsoleGreeting();
  }, []);

  return (
    <ThemeProvider>
      <QueryClientProvider client={queryClient}>
        <Suspense fallback={null}>
          <ProjectContextProvider>
            <MotionConfig reducedMotion="user">
              <RealtimeProvider>{children}</RealtimeProvider>
            </MotionConfig>
          </ProjectContextProvider>
        </Suspense>
        <ThemedToaster />
      </QueryClientProvider>
    </ThemeProvider>
  );
}

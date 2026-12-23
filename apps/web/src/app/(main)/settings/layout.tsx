import type { Metadata } from 'next';
import type { ReactNode } from 'react';
import { SettingsNav } from '@/components/settings/settings-nav';

export const metadata: Metadata = {
  title: 'Settings',
  description: 'Manage your account, preferences, and team settings',
};

export default function SettingsLayout({ children }: { children: ReactNode }) {
  return (
    <div className="flex max-w-6xl flex-col gap-8 md:flex-row lg:gap-12">
      <aside className="shrink-0 md:sticky md:top-header md:w-44 md:self-start">
        <SettingsNav />
      </aside>
      <div className="min-h-[calc(100vh-8rem)] min-w-0 flex-1">{children}</div>
    </div>
  );
}

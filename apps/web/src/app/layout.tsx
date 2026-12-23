import type { Metadata, Viewport } from 'next';
import { Fira_Code, Saira } from 'next/font/google';
import { PublicEnvScript } from 'next-dynenv';
import type { ReactNode } from 'react';

import { Providers } from '@/components/providers';

import './globals.css';

// Variable on both weight and width: headings use the wide cuts.
const saira = Saira({
  variable: '--font-saira',
  subsets: ['latin'],
  axes: ['wdth'],
  display: 'swap',
});

const firaCode = Fira_Code({
  variable: '--font-fira-code',
  subsets: ['latin'],
  display: 'swap',
});

export const metadata: Metadata = {
  title: 'Sibyl: collective intelligence',
  description:
    "One hivemind for your whole team's agents. Cross-agent memory, tasks and messages on a server you run.",
};

export const viewport: Viewport = {
  width: 'device-width',
  initialScale: 1,
  themeColor: '#07050d',
};

// Inline script to prevent FOUC (theme + sidebar rail) - runs before React hydrates
const themeScript = `
(function() {
  const stored = localStorage.getItem('sibyl-theme');
  let theme = 'neon';
  if (stored === 'neon' || stored === 'dawn') {
    theme = stored;
  } else if (stored === 'system' || !stored) {
    theme = window.matchMedia('(prefers-color-scheme: light)').matches ? 'dawn' : 'neon';
  }
  document.documentElement.setAttribute('data-theme', theme);
  try {
    if (localStorage.getItem('sibyl-sidebar-collapsed') === 'true') {
      document.documentElement.setAttribute('data-sidebar', 'collapsed');
    }
  } catch (_) {}
})();
`;

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    // A custom property resolves var() where it is declared, so the :root
    // theme tokens --font-sans and --font-mono need the next/font variables
    // on <html>. On <body> they arrive too late and the tokens go invalid.
    <html lang="en" className={`${saira.variable} ${firaCode.variable}`} suppressHydrationWarning>
      <head>
        {/* biome-ignore lint/security/noDangerouslySetInnerHtml: FOUC prevention requires inline script */}
        <script dangerouslySetInnerHTML={{ __html: themeScript }} />
        <PublicEnvScript />
      </head>
      <body className="antialiased bg-sc-bg-dark">
        <Providers>{children}</Providers>
      </body>
    </html>
  );
}

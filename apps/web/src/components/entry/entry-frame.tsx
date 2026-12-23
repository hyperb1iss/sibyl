import type { ReactNode } from 'react';
import { SibylLogo } from '@/components/brand/sibyl-logo';
import { APP_CONFIG } from '@/lib/constants/app';
import { Comb } from './comb';

/** The frame around every screen a person sees before they are inside. */
export function EntryFrame({
  children,
  lit,
  mark,
  as: Content = 'main',
}: {
  children: ReactNode;
  /** How much of the honeycomb is filled in, from 0 to 1. */
  lit?: number;
  /** False leaves the logo's cell empty. */
  mark?: boolean;
  /** `div` where the frame sits on top of a page that has its own main. */
  as?: 'main' | 'div';
}) {
  return (
    <div className="relative min-h-dvh overflow-x-clip bg-sc-bg-dark lg:grid lg:grid-cols-[minmax(0,1fr)_minmax(0,1.05fr)]">
      <SibylLogo
        unfold
        className="absolute top-6 left-5 z-10 h-14 sm:left-10 lg:top-10 lg:left-[clamp(2.5rem,6vw,6rem)]"
      />
      <div className="relative h-60 lg:sticky lg:top-0 lg:order-last lg:h-dvh">
        <Comb
          lit={lit}
          mark={mark}
          className="absolute top-0 right-0 h-full w-1/2 lg:h-[74dvh] lg:w-full"
        />
        <p className="absolute bottom-0 left-5 text-[2.125rem] leading-[0.92] font-extrabold tracking-tight font-widest sm:left-10 lg:bottom-[clamp(1.5rem,5vh,3.5rem)] lg:left-0 lg:text-[clamp(3.25rem,6.2vw,7.5rem)]">
          {APP_CONFIG.TAGLINE.split(' ').map(word => (
            <span key={word} className="block">
              {word}{' '}
            </span>
          ))}
        </p>
      </div>
      <Content className="flex flex-col px-5 pt-10 pb-14 sm:px-10 lg:justify-center lg:px-[clamp(2.5rem,6vw,6rem)] lg:pt-32">
        <div className="w-full max-w-xl">{children}</div>
      </Content>
    </div>
  );
}

import type { ReactNode } from 'react';
import type { IconComponent } from '@/components/ui/icons';
import { iconName } from '@/components/ui/kind-hex';

/** A button or link sitting on a solid block of color. */
export const HEAD_ACTION =
  'inline-flex min-h-12 items-center gap-2.5 bg-fill-ink px-5 text-left font-semibold text-fill-paper transition-colors duration-100 hover:bg-fill-slate disabled:opacity-60';
/** A field sitting on a solid block of color. */
export const HEAD_FIELD =
  'mt-1.5 w-full border-b-3 border-transparent bg-fill-ink px-4 py-3 text-lg font-normal text-fill-paper placeholder:text-fill-paper/65 focus:border-fill-paper focus:outline-none';

/** The icon that leads a button in a head. */
export function HeadIcon({ icon: Icon }: { icon: IconComponent }) {
  return <Icon width={20} height={20} strokeWidth={2} aria-hidden="true" className="shrink-0" />;
}

/** Past this many characters a title is a sentence, and gets set like one. */
const LONG_TITLE = 56;

/** The size of a head's title: a poster while it is a name, calmer once it runs on. */
export function headTitle(title: string): string {
  return title.length > LONG_TITLE
    ? 'max-w-[26em] text-[clamp(1.625rem,2.6vw,2.375rem)] leading-[1.08] text-balance break-words'
    : 'max-w-[18em] text-[clamp(2.375rem,4.3vw,3.875rem)] leading-[0.98] text-balance break-words';
}

const PAD = 'px-[clamp(1.375rem,3vw,2.75rem)] pt-8 pb-9';

/** One project, epic or task, set large on the color of the state it is in. */
export function WorkHead({
  as: Title = 'h1',
  fill,
  icon: Icon,
  iconLabel,
  eyebrow,
  title,
  lead,
  aside,
  children,
}: {
  /** `h2` where the page has a headline of its own. */
  as?: 'h1' | 'h2';
  fill: string;
  /** Stands for the state. */
  icon?: IconComponent;
  /** The state's name, where the eyebrow does not say it. */
  iconLabel?: string;
  /** What it is and where it belongs: "task in Orders". */
  eyebrow: ReactNode;
  title: string;
  lead?: ReactNode;
  /** Something to look at beside the words. */
  aside?: ReactNode;
  children?: ReactNode;
}) {
  return (
    <div className={`flex flex-wrap items-center gap-x-12 gap-y-8 ${PAD} ${fill}`}>
      <div className="flex min-w-0 flex-[1_1_20rem] flex-col gap-5">
        <p className="flex items-center gap-2.5 text-lg leading-snug font-semibold">
          {Icon && (
            <span {...iconName(iconLabel)} className="flex shrink-0">
              <Icon width={24} height={24} strokeWidth={2.2} aria-hidden="true" />
            </span>
          )}
          <span className="min-w-0">{eyebrow}</span>
        </p>
        <Title className={`font-extrabold font-widest tracking-[-0.02em] ${headTitle(title)}`}>
          {title}
        </Title>
        {lead && (
          <div className="max-w-[26em] text-xl leading-snug font-medium break-words">{lead}</div>
        )}
        {children}
      </div>
      {aside}
    </div>
  );
}

/** The same block with a form in it. */
export function WorkHeadForm({
  fill,
  onSubmit,
  children,
}: {
  fill: string;
  onSubmit: () => void;
  children: ReactNode;
}) {
  return (
    <form
      onSubmit={event => {
        event.preventDefault();
        onSubmit();
      }}
      className={`flex flex-col gap-5 ${PAD} ${fill}`}
    >
      {children}
    </form>
  );
}

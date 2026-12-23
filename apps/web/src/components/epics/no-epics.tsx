import { CommandLine } from '@/components/net/net-primitives';

/** What an epic is and how the first one gets made. */
export function NoEpics({ project }: { project?: string }) {
  return (
    <div>
      <h1 className="text-display text-balance">
        {project ? `no epics in ${project} yet.` : 'no epics yet.'}
      </h1>
      <p className="mt-5 max-w-[34em] text-xl text-sc-fg-muted">
        An epic is one goal too big for a single task, like "faster checkout". It holds every task
        that gets you there, whichever agent picks them up, so you can see how close it is.
      </p>
      <div className="mt-9 grid gap-1 lg:grid-cols-2">
        <section className="bg-fill-cyan px-6.5 pt-6 pb-8 text-fill-ink">
          <h2 className="text-title">ask an agent</h2>
          <p className="mt-2 text-xl leading-snug font-medium">
            "Make an epic for faster checkout and split it into tasks." Any agent connected to Sibyl
            knows how.
          </p>
        </section>
        <section className="bg-sc-bg-elevated px-6.5 pt-6 pb-8">
          <h2 className="text-title">or type it yourself</h2>
          <p className="mt-2 mb-4 text-xl leading-snug">In a folder linked to your project:</p>
          <CommandLine command='sibyl epic create --title "Faster checkout"' />
        </section>
      </div>
    </div>
  );
}

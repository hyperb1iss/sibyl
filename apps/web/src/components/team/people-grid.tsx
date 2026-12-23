import { Children, type ReactNode } from 'react';

const FULL = '@5xl:col-span-6';
const HALF = '@5xl:col-span-3';
const THIRD = '@5xl:col-span-2';

/**
 * How wide each card is when there is room for three across. Rows are always
 * full: what would be left over at the end goes on top as wider cards, for
 * the people who come first.
 */
export function cardSpan(index: number, count: number): string {
  if (count === 1) return FULL;
  const left = count % 3;
  const wide = left === 1 ? 4 : left;
  return index < wide ? HALF : THIRD;
}

/** Person cards, sized by how many there are. */
export function PeopleGrid({ children }: { children: ReactNode }) {
  const cards = Children.toArray(children);
  return (
    <div className="@container">
      <div className="grid gap-1 @2xl:grid-cols-2 @5xl:grid-cols-6">
        {cards.map((card, index) => (
          <div key={index} className={`flex min-w-0 ${cardSpan(index, cards.length)}`}>
            {card}
          </div>
        ))}
      </div>
    </div>
  );
}

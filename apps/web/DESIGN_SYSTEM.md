# SilkCircuit design system

How the Sibyl web app looks, and the rules that keep it that way. Tokens live in
[`src/app/globals.css`](src/app/globals.css), shared components in
[`src/components/ui/`](src/components/ui/), and the logo in
[`src/components/brand/`](src/components/brand/).

The look in one line: flat blocks of saturated color, wide type, square edges, and hexagons where
something needs a shape. A screen reads from across the room. Color tells you what a thing is before
you read its name.

## The rules

1. **Magenta means one thing.** It marks what is selected, or the action you are about to take.
   Never use it for a category, a status, a person or decoration.
2. **Flat.** No gradients, glows, blurs, shadows, tinted chips or rounded corners.
3. **No boxes inside boxes.** Group with space and with solid blocks. Separate neighbors with a 4px
   gap that shows the page (`gap-1`), never with a border or a hairline.
4. **Say it once.** If a description repeats the title, leave it out. If the header has a button,
   the page does not have it again.
5. **Lead with the answer.** The big line at the top is a fact ("15 to go."), not a page name, when
   there is a fact worth leading with. It says what moved ("213 done this week."), never what went
   wrong: a few blocked tasks do not get to speak for the week. What needs a person gets a row of
   its own further down.
6. **One line each.** A list shows an icon, a title and where it belongs. Descriptions wait on the
   page you open. A paragraph never sits on a block of color.
7. **Plumbing stays out of sight.** IDs, scores, scope keys and policy codes belong behind
   "details", if anywhere.

## Color

There are two families, and mixing them up is the most common mistake.

| Family   | Use for                       | Behavior                                  |
| -------- | ----------------------------- | ----------------------------------------- |
| `sc-*`   | text, icons, thin marks       | tuned per theme to stay readable          |
| `fill-*` | solid blocks with text on top | identical in both themes, paired with ink |

Text on a `fill-*` block is `text-fill-ink`. The one exception is `fill-slate`, which takes
`text-fill-paper`. Never put `text-sc-*` on a fill: it changes with the theme and the fill does not.

```tsx
<p className="text-sc-coral">blocked</p>                      // words on the page
<div className="bg-fill-coral text-fill-ink">blocked</div>    // a block of color
```

Surfaces, from the back forward:

| Token             | Role                                          |
| ----------------- | --------------------------------------------- |
| `sc-bg-dark`      | the page, and every gap between blocks        |
| `sc-bg-base`      | the sidebar                                   |
| `sc-bg-elevated`  | rows, panels, cards                           |
| `sc-bg-highlight` | text fields                                   |
| `sc-bg-surface`   | hover on a row, menus and other layers on top |

Text is `sc-fg-primary`, or `sc-fg-muted` for what supports it. Both clear 4.5:1 on every surface in
both themes. `sc-fg-subtle` is for marks and disabled controls.

### What each color says

Take these from code instead of picking a hue by hand.

- **Kinds of memory:** `getEntityFill(kind)` for a block and `getEntityLabel(kind)` for its name on
  screen (an `error_pattern` reads "gotcha"). They live in `@/lib/constants/entities`.
- **Task status:** `TASK_STATUS_CONFIG` in `@/lib/constants/tasks`. Backlog slate, todo sky, doing
  cyan, blocked coral, review yellow, done violet.
- **Priority** is weight, not a hue. "high" is bold; only critical gets a color, red.
- **Outcomes:** green worked, yellow needs a look, red failed or destroys something.
- **People** get a color from `PersonAvatar`, which never hands out magenta.

## Type

Saira for everything, Fira Code for code, commands and IDs. Saira is variable, so a heading is made
of weight and width together.

| Utility                           | Use                                              |
| --------------------------------- | ------------------------------------------------ |
| `text-display`                    | the one big line at the top of a page            |
| `text-title`                      | section headings                                 |
| `text-xl font-semibold font-wide` | the title of a row or card                       |
| `font-widest font-extrabold`      | big numbers                                      |
| `text-base`, `text-lg`            | everything you read                              |
| `text-sm`                         | supporting facts. Nothing people read is smaller |

Headings, navigation, buttons and labels are lowercase. Write them that way, or add the `lowercase`
class where the words come from a config other places use. Never put that class on something a
person named: Sibyl, Claude Code, Orders and a task's title keep their real casing. Sentences in
running text use normal case. Headings inherit their color, so they work on a filled block.

## Hexagons

`hex` clips an element to a pointy-top hexagon. Give it a width and it works out its height. Inside
a flex row it also needs `shrink-0`, and `h-fit` so that the row can place it but not stretch it.

A hexagon marks a memory, a person, a project or where a task stands. Do not scatter them as
decoration, and do not nest outlined ones: rings inside rings read as an eye.

## Icons

Every row in a list starts with a hexagon that has an icon on it, from
[`src/components/ui/kind-hex.tsx`](src/components/ui/kind-hex.tsx). It says what the thing is, so
the row does not have to spell it out.

```tsx
<KindHex type={memory.entity_type} />        // decision, gotcha, how-to
<StatusHex status={task.metadata.status} />  // doing, review, blocked
<HexIcon icon={Lock} fill="bg-fill-red text-fill-ink" label="refused" />
```

- Each names itself to a screen reader and on hover. Pass `labelled={false}` only when the word is
  right beside it.
- The icon for a kind lives in `entity-icon.tsx`, and the ones for a status or a priority in
  `icons.tsx`. Use those everywhere, so a gotcha looks the same on every page.
- Priority is a mark on what should go sooner (`PriorityMark`). Everything else has none.
- A button gets an icon when it does something or leaves the page. Tabs are words.

## Patterns to copy

| When you need                          | Copy                                                       |
| -------------------------------------- | ---------------------------------------------------------- |
| a list led by what kind of thing it is | `components/entities/memory-row.tsx`                       |
| a task on one line                     | `components/tasks/task-rows.tsx`                           |
| numbers you take in at a glance        | `components/team/did-marks.tsx`                            |
| a count that heads a column            | `components/tasks/kanban-board.tsx`                        |
| a list with the item beside it         | `components/memory/memory-reader.tsx`                      |
| one thing, set large on its color      | `components/memory/memory-article.tsx`                     |
| what happened, along a line of time    | `components/streams/stream-lane.tsx`                       |
| something opened beside the page       | `components/streams/stream-panel.tsx`                      |
| an empty page that starts something    | `components/home/first-run.tsx`                            |
| tabs between pages of one section      | `components/layout/section-tabs.tsx` (from the nav config) |

A row is `bg-sc-bg-elevated`, turns `bg-sc-bg-surface` on hover, and is one link or button.
Selected, it takes the fill of its kind, or magenta when it has none.

## The sidebar

Everything in it hangs on one line, 32px from the left. The logo's hexagon, the icons and the avatar
are centered on it, and names start at 56px. It is also the middle of the folded sidebar, so nothing
moves sideways when it folds. The menu behind your name has the width and the columns of the
sidebar.

A place you go to for work is a row at the top. What is about you or the app (settings, theme, sign
out) is in the menu, and your row turns magenta while you are in settings.

## Interaction

- **Focus** is a 3px cyan outline set once in `globals.css`. Do not write focus classes. Rows that
  touch the edge of their container add `-outline-offset-3` so it is not cut off. To clamp a name,
  clamp the link and not the heading around it, which would cut the outline.
- **Targets** are at least 44px tall on anything you tap.
- **Motion** answers an action or marks one arrival. Hover changes color in 100ms and moves nothing.
  Lists do not fade or slide in. Everything stops under `prefers-reduced-motion`. The graph is the
  one place that moves more: its cells travel when it is regrouped and land when they are saved,
  because where each one goes is what the motion says.
- **Loading** draws the shape of what is coming in `bg-sc-bg-elevated` blocks with `animate-pulse`.
- **Errors** say what happened and what to do. **Empty states** say what will land here and offer
  the action that starts it.

## Themes

`neon` is dark and `dawn` is light, switched by `data-theme` on the root. `system` follows the
computer until someone picks. `useTheme()` reads the choice; it is not a React context, because a
context value that changes during hydration makes React throw away server-rendered pages.

Canvas drawings cannot read CSS variables. They take hex values through `getEntityHex(kind)` and
must be drawn again when the theme changes.

Look at every screen in neon, in dawn and at 390px wide before calling it done.

## Words

Write for someone who has never seen the code. A memory is "saved", not "ingested" or "projected". A
button names what happens ("save", "delete this memory"), and the message after it uses the same
word. No exclamation marks, no "successfully", no arrows after links, no emoji in the interface.
"collective intelligence" is the tagline: it belongs on the way in (sign-in, setup, docs), not in
the everyday chrome.

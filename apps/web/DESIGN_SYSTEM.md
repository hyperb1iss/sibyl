# SilkCircuit Design System

Read this before you add or change interface code in the Sibyl web app. It has the rules a change
must follow, the color tokens, and an index of the components you can use. The tokens are defined in
[`src/app/globals.css`](src/app/globals.css), and the components are in
[`src/components/ui/`](src/components/ui/).

To see the components, run `moon run web:storybook` and open `http://localhost:6006`.

## Rules

A change is not done until it holds to these rules in **both** themes. No lint rule or test checks
the color, native-control or radius rules, so look for them in review.

1. **No raw color values in `className` or inline `style`.** Every color comes from a `--sc-*`
   token, an `--entity-*` variable, or `color-mix` on one. So `bg-sc-bg-elevated text-sc-fg-primary`
   is right, and `bg-[#…]`, `text-[#…]`, inline `rgba()`, and `bg-gray-800 text-white` are wrong.
   The only exceptions are the force-graph canvas, which keeps hex values for each theme, and
   code-language brand colors.
2. **No native browser controls.** Use `ConfirmDialog` or `toast` for `window.confirm` and
   `window.alert`, `Select` for `<select>`, and `Dialog` for a hand-made `fixed inset-0` modal.
3. **Four corner sizes:** `rounded` (chips, keys), `rounded-lg` (buttons, inputs), `rounded-xl`
   (cards, panels, dialogs), and `rounded-full` (pills, dots). No `rounded-2xl` or `rounded-md`.
4. **Cards and modals use `bg-sc-bg-elevated`.** The layer behind a modal uses `bg-sc-bg-dark/70` to
   `/80`, never `bg-black/*`. Glows use `shadow-glow-*`, never a fixed `rgba()`.
5. **Every interactive element** has an accessible name and the [focus ring](#focus-ring). A card
   title never turns `text-white` on hover, because white is invisible on the light theme.
6. **Build complex controls on Radix UI,** which handles keyboard and screen reader use. The
   components below already do.
7. **Move things only for a reason,** such as showing where an element came from. Use the
   [animation classes](#shadows-and-motion), or `motion/react` for elements that enter and leave.
8. **Design for small screens first,** then add `md:` and `lg:` steps. `xs:` (475 px) also exists.

## Colors

### Core Colors

OKLCH writes a color as lightness, chroma (how vivid it is) and hue. `neon` is the dark theme and
`dawn` the light one; see [Theming](#theming).

| Token            | OKLCH (neon)          | Use                                            |
| ---------------- | --------------------- | ---------------------------------------------- |
| `--sc-purple`    | `oklch(64% 0.31 328)` | Primary actions, "doing", keywords, importance |
| `--sc-magenta`   | `oklch(70% 0.32 328)` | Secondary accent, `topic` entity               |
| `--sc-cyan`      | `oklch(92% 0.16 180)` | Interactions, focus, links, "todo"             |
| `--sc-coral`     | `oklch(72% 0.22 350)` | Data, hashes, numbers                          |
| `--sc-yellow`    | `oklch(95% 0.13 105)` | Warnings, "review", attention                  |
| `--sc-green`     | `oklch(88% 0.23 145)` | Success, "done", confirmations                 |
| `--sc-red`       | `oklch(68% 0.22 25)`  | Errors, danger, "blocked"                      |
| `--sc-orange`    | `oklch(78% 0.16 60)`  | Epic identity, `guide`/`epic` entities         |
| `--sc-on-accent` | `oklch(100% 0 0)`     | Text/icons on saturated fills (the only white) |

### Backgrounds

| Token               | OKLCH (neon)           | Role (both themes)                             |
| ------------------- | ---------------------- | ---------------------------------------------- |
| `--sc-bg-dark`      | `oklch(6% 0.015 285)`  | Page body background                           |
| `--sc-bg-base`      | `oklch(10% 0.02 285)`  | Sidebar, page containers, NON-card panels      |
| `--sc-bg-elevated`  | `oklch(17% 0.03 285)`  | **Cards, modals, dropdowns** (the pop surface) |
| `--sc-bg-highlight` | `oklch(14% 0.025 285)` | Hover states, count chips, inset pills         |
| `--sc-bg-surface`   | `oklch(21% 0.035 285)` | Active states, deep wells, dividers            |

In dawn the lightness order changes: `bg-dark` is the lavender page (95%), `bg-base` is 97%, and
`bg-elevated` is pure white (100%). That is why cards and modals never use `bg-sc-bg-base`: on dawn,
a card on `base` does not stand out from the page.

### Text and Borders

| Token               | OKLCH (neon)           | Use                                   |
| ------------------- | ---------------------- | ------------------------------------- |
| `--sc-fg-primary`   | `oklch(98% 0.005 110)` | Body text, headings                   |
| `--sc-fg-secondary` | `oklch(80% 0.02 280)`  | Section titles, mid-tier labels       |
| `--sc-fg-muted`     | `oklch(62% 0.035 280)` | Secondary text, captions, hints       |
| `--sc-fg-subtle`    | `oklch(42% 0.03 280)`  | Only borders, dividers, disabled text |

`--sc-fg-subtle` has a contrast of about 2.8:1 against the dawn page. Do not use it for text people
need to read. Use `--sc-fg-muted` or stronger.

### Entity and Status Colors

An entity is one item in the knowledge graph, such as a task or a pattern. Its color comes from its
type, through `getEntityStyles(type)` or `getEntityColorVar(type)` from `@/lib/constants/entities`.
Behind them are CSS variables such as `--entity-task` and `--entity-error-pattern`, which point to
the core colors, and Tailwind classes such as `bg-entity-task`.

The status maps (`TASK_STATUS_CONFIG`, `EPIC_STATUS_CONFIG`, `CRAWL_STATUS_CONFIG`) have the same
shape (`color: var(--sc-*)`, `bg-sc-*/20`, `text-sc-*`).

The force-graph canvas cannot read CSS variables, so it takes hex values that depend on the theme
(`CANVAS_COLORS`, `canvasNodeColor`).

Every token is also a Tailwind class, and takes an opacity: `bg-sc-purple/20`, `text-sc-cyan`,
`border-sc-fg-subtle/20`.

## Theming

The web app has two themes, chosen by a `data-theme` attribute on the root element:

- `neon`, the dark one: deep purple-black backgrounds and bright accents. The tables above show its
  values.
- `dawn`, the light one: soft lavender-gray backgrounds and deeper accents, for contrast.

Until someone picks a theme, the app uses `system`, which follows the operating system.
`ThemeToggle` cycles through the three, also with Cmd/Ctrl+Shift+L while it is on the page.

Every token has a value for each theme, so code that uses tokens works in both. Check your change in
both before you call it done.

## Focus Ring

A cyan ring with an offset in the color of the surface below it: `-elevated` on cards, and `-base`
on the page and the sidebar.

```tsx
className =
  "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sc-cyan focus-visible:ring-offset-2 focus-visible:ring-offset-sc-bg-elevated";
```

## Components

Look here before you write a new control. Import these from `@/components/ui`:

| Component                                            | Use it for                                                                                                                 | Options                                                                                                                   |
| ---------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------- |
| `Button`                                             | Actions                                                                                                                    | `variant`: `primary`, `secondary`, `ghost`, `danger`, `outline`, `link`. `size`: `sm`, `md`, `lg`. Also `loading`, `icon` |
| `ColorButton`, `GradientButton`                      | An action in one accent color, or the most important one on a page                                                         | `color` or `gradient`, and `size`                                                                                         |
| `IconButton`                                         | An action shown as an icon                                                                                                 | `label` is required, and is what screen readers say                                                                       |
| `Card`                                               | Grouped content                                                                                                            | `variant`: `default`, `elevated`, `interactive`, `bordered`, `error`, `warning`, `success`. Also `glow`                   |
| `Dialog`                                             | Modals. Compose it from `DialogContent`, `DialogHeader`, `DialogTitle`, `DialogDescription`, `DialogFooter`, `DialogClose` | `size` on `DialogContent`: `sm`, `md`, `lg`, `xl`, `full`                                                                 |
| `ConfirmDialog`                                      | "Are you sure?"                                                                                                            | `variant`, `confirmLabel`, `cancelLabel`, `loading`                                                                       |
| `Select`                                             | Choosing one value from a list                                                                                             | `SelectTrigger`, `SelectValue`, `SelectContent`, `SelectGroup`, `SelectLabel`, `SelectItem`                               |
| `DropdownMenu`                                       | A menu of actions                                                                                                          | `destructive` on an item. Also checkbox and radio items                                                                   |
| `FormField`, `FormFieldInline`, `FormSection`        | The layout of a form                                                                                                       | `label`, `description`, `error`                                                                                           |
| `Input`, `SearchInput`, `Textarea`, `Label`          | Text entry                                                                                                                 | `icon` (left) and `error` on `Input`                                                                                      |
| `Checkbox`, `RadioGroup`, `Switch`                   | Other form values                                                                                                          | `label`, `description`. `Checkbox` also takes `checked="indeterminate"`, and `Switch` a `size`                            |
| `Table`                                              | Rows of data                                                                                                               | `striped`, `compact`. `sortable` on `TableHead`, `interactive` and `selected` on `TableRow`. `TableEmpty` for no rows     |
| `Tabs`                                               | Switching views                                                                                                            | `variant`: `underline`, `pills`, `enclosed`                                                                               |
| `Accordion`, `AccordionCard`                         | Sections that open and close                                                                                               | The card version draws each section as a card                                                                             |
| `Pagination`, `SimplePagination`, `PageSizeSelector` | Paging                                                                                                                     | `size`: `sm`, `md`                                                                                                        |
| `EntityBadge`, `RelationshipBadge`, `StatusBadge`    | The type of an entity or link, or a status                                                                                 | `showIcon` on `EntityBadge`. `pulse` and `variant` (`dot`, `chip`) on `StatusBadge`                                       |
| `RemovableBadge`, `BadgeList`                        | Tags a person can remove                                                                                                   | `color`, `onRemove`                                                                                                       |
| `Toggle`, `FilterChip`, `TagChip`, `EntityTypeChip`  | Turning a filter on and off                                                                                                | `active`. `EntityTypeChip` also takes a `count`                                                                           |
| `Tooltip`, `InfoTooltip`, `Hint`                     | Extra explanation                                                                                                          | `side` on `Tooltip`: `top`, `bottom`, `left`, `right`                                                                     |
| `Progress`, `ScoreBar`, `CircularProgress`           | How far along, or how good. `ScoreBar` takes a value from 0 to 1                                                           | `size`, `color`                                                                                                           |
| `Spinner`, `LoadingState`, `ProgressSpinner`         | Waiting                                                                                                                    | `variant`: `default`, `orbital`, `gradient`. `message` on `LoadingState`                                                  |
| `Skeleton`, `SkeletonCard`, `SkeletonList`           | The shape of content that is loading                                                                                       | `count` on `SkeletonList`                                                                                                 |
| `Markdown`                                           | Text a person or an agent wrote in Markdown                                                                                | `content`                                                                                                                 |

On `Card`, only `elevated` uses `bg-sc-bg-elevated`. `default` and `interactive` use
`bg-sc-bg-base`, so they barely stand out from the page on dawn.

These are not in the index file, so import them from their own file, for example
`@/components/ui/empty-state`:

| File               | Has                                                                                                             |
| ------------------ | --------------------------------------------------------------------------------------------------------------- |
| `empty-state`      | `EmptyState`, `ErrorState`, `SuccessState`, and ready-made empty states for tasks, projects, search, and others |
| `icons`            | Every icon the app uses, under one set of names. Add a new icon there                                           |
| `entity-icon`      | `EntityIcon`, the icon of an entity type                                                                        |
| `virtualized-list` | `VirtualizedList`, for lists too long to draw at once                                                           |
| `theme-toggle`     | `ThemeToggle`, `ThemeToggleCompact`                                                                             |
| `command-palette`  | The command palette                                                                                             |

When you add a component, add a story for it in `src/components/ui/stories/`, and a row here.

## Shadows and Motion

| Class                                                                | Use                                                        |
| -------------------------------------------------------------------- | ---------------------------------------------------------- |
| `shadow-card`, `shadow-card-elevated`, `shadow-card-hover`           | The depth of a card at rest, raised, and under the pointer |
| `shadow-glow-purple`, `-cyan`, `-coral`, `-green`, `-yellow`, `-red` | Emphasis, in the color of its meaning                      |
| `animate-fade-in`, `animate-slide-up`                                | Content that appears                                       |
| `animate-pulse-glow`                                                 | Something that is active                                   |
| `animate-shimmer`                                                    | Loading                                                    |

For people who ask their system for less motion, `globals.css` turns all of these off.

## Typography

`font-sans` is Space Grotesk, and `font-mono` is Fira Code. Use `font-mono` for IDs, hashes, and
code.

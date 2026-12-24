import {
  Book,
  BoxIso,
  Calendar,
  ChatLines,
  CheckSquare,
  Code,
  CodeBrackets,
  Cube,
  Folder,
  GitFork,
  Globe,
  GraduationCap,
  Group,
  Hashtag,
  Heart,
  Hexagon,
  LightBulbOn,
  Map as MapIcon,
  MapPin,
  MultiplePages,
  Notes,
  OpenBook,
  Page,
  PageEdit,
  PinSolid,
  Puzzle,
  Settings,
  ShieldCheck,
  Star,
  TaskList,
  Terminal,
  Tools,
  User,
  WarningTriangleSolid,
} from 'iconoir-react';
import type { IconComponent } from '@/components/ui/icons';
import type { EntityType } from '@/lib/constants/entities';

// Map entity types to Iconoir icons
const ENTITY_ICON_MAP: Record<EntityType, IconComponent> = {
  pattern: Puzzle,
  rule: ShieldCheck,
  template: PageEdit,
  guide: OpenBook,
  tool: Tools,
  language: Code,
  topic: Hashtag,
  episode: GraduationCap,
  procedure: TaskList,
  knowledge_source: Book,
  config_file: Settings,
  slash_command: Terminal,
  task: CheckSquare,
  project: Folder,
  team: Group,
  epic: MultiplePages,
  error_pattern: WarningTriangleSolid,
  milestone: Star,
  source: Globe,
  document: Book,
  note: Notes,
  concept: Hexagon,
  file: Page,
  function: CodeBrackets,
  decision: GitFork,
  plan: MapIcon,
  idea: LightBulbOn,
  claim: PinSolid,
  preference: Heart,
  person: User,
  place: MapPin,
  event: Calendar,
  session: ChatLines,
  domain: Hexagon,
  artifact: BoxIso,
};

// Fallback icon for unknown types
const DEFAULT_ICON = Cube;

/** The icon for a kind of thing, unknown kinds included. */
export function entityIcon(type: string): IconComponent {
  return ENTITY_ICON_MAP[type as EntityType] ?? DEFAULT_ICON;
}

interface EntityIconProps {
  type: string;
  size?: number;
  className?: string;
}

export function EntityIcon({ type, size = 14, className = '' }: EntityIconProps) {
  const Icon = entityIcon(type);
  return (
    <Icon width={size} height={size} strokeWidth={2} aria-hidden="true" className={className} />
  );
}

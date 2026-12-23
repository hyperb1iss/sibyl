import {
  ArrowRight,
  Book,
  Calendar,
  ChatBubble,
  CheckCircle,
  Circle,
  Code,
  CodeBrackets,
  Combine,
  Cube,
  EditPencil,
  Flare,
  Flash,
  Folder,
  Globe,
  Group,
  Hashtag,
  Heart,
  Hexagon,
  Journal,
  Label,
  LightBulb,
  List,
  MapPin,
  MultiplePages,
  Package,
  Page,
  QuoteMessage,
  Settings,
  Star,
  Terminal,
  User,
  WarningTriangle,
} from 'iconoir-react';
import type { ComponentType, SVGProps } from 'react';
import type { EntityType } from '@/lib/constants/entities';

type IconComponent = ComponentType<SVGProps<SVGSVGElement>>;

// Map entity types to Iconoir icons
const ENTITY_ICON_MAP: Record<EntityType, IconComponent> = {
  pattern: Combine,
  rule: Flash,
  template: EditPencil,
  guide: Label,
  tool: Settings,
  language: Code,
  topic: Hashtag,
  episode: Flare,
  procedure: ArrowRight,
  knowledge_source: Book,
  config_file: Settings,
  slash_command: Terminal,
  task: List,
  project: Folder,
  team: Group,
  epic: MultiplePages,
  error_pattern: WarningTriangle,
  milestone: Star,
  source: Globe,
  document: Journal,
  note: EditPencil,
  concept: Circle,
  file: Page,
  function: CodeBrackets,
  decision: CheckCircle,
  plan: List,
  idea: LightBulb,
  claim: QuoteMessage,
  preference: Heart,
  person: User,
  place: MapPin,
  event: Calendar,
  session: ChatBubble,
  domain: Hexagon,
  artifact: Package,
};

// Fallback icon for unknown types
const DEFAULT_ICON = Cube;

interface EntityIconProps {
  type: string;
  size?: number;
  className?: string;
}

export function EntityIcon({ type, size = 14, className = '' }: EntityIconProps) {
  const Icon = ENTITY_ICON_MAP[type as EntityType] ?? DEFAULT_ICON;
  return <Icon width={size} height={size} className={className} />;
}

// Export the map for direct access if needed
export { ENTITY_ICON_MAP };

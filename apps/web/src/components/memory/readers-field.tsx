'use client';

import { useId } from 'react';
import { Input, Label } from '@/components/ui/input';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { useProjectNames } from './use-people';

export type ReadersScope = 'private' | 'project' | 'team' | 'delegated';

/** Who gets to read something, and which project, team or agent when it is one of those. */
export interface Readers {
  scope: ReadersScope;
  key: string;
}

export const ONLY_ME: Readers = { scope: 'private', key: '' };

const LABELS: Record<ReadersScope, string> = {
  private: 'only me',
  project: 'everyone on a project',
  team: 'everyone on a team',
  delegated: 'one agent',
};

/** Whether the choice says enough to be used. */
export function readersKnown({ scope, key }: Readers): boolean {
  return scope === 'private' || key.trim() !== '';
}

export function ReadersField({
  value,
  onChange,
  scopes,
}: {
  value: Readers;
  onChange: (value: Readers) => void;
  scopes: ReadersScope[];
}) {
  const id = useId();
  const projects = [...useProjectNames()].sort(([, a], [, b]) => a.localeCompare(b));
  const setKey = (key: string) => onChange({ ...value, key });

  return (
    <div className="grid gap-x-1 gap-y-5 sm:grid-cols-2">
      <div>
        <Label htmlFor={`${id}-scope`}>who can read it?</Label>
        <Select
          value={value.scope}
          onValueChange={scope => onChange({ scope: scope as ReadersScope, key: '' })}
        >
          <SelectTrigger id={`${id}-scope`}>
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {scopes.map(scope => (
              <SelectItem key={scope} value={scope}>
                {LABELS[scope]}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>
      {value.scope === 'project' && projects.length > 0 && (
        <div>
          <Label htmlFor={`${id}-key`}>which project?</Label>
          <Select value={value.key} onValueChange={setKey}>
            <SelectTrigger id={`${id}-key`}>
              <SelectValue placeholder="pick a project" />
            </SelectTrigger>
            <SelectContent>
              {projects.map(([projectId, name]) => (
                <SelectItem key={projectId} value={projectId}>
                  {name}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
      )}
      {value.scope !== 'private' && !(value.scope === 'project' && projects.length > 0) && (
        <div>
          <Label htmlFor={`${id}-key`}>
            {value.scope === 'delegated' ? 'its delegation key' : `the ${value.scope}'s ID`}
          </Label>
          <Input
            id={`${id}-key`}
            value={value.key}
            onChange={event => setKey(event.target.value)}
          />
        </div>
      )}
    </div>
  );
}

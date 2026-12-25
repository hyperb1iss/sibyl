'use client';

import { type KeyboardEvent, type ReactNode, useId, useState } from 'react';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { Input, Textarea } from '@/components/ui/input';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import type { TaskPriority } from '@/lib/api/work-items';
import { TASK_PRIORITIES } from '@/lib/constants/tasks';

// Radix Select forbids an empty-string item value, so "none" is a sentinel that
// maps back to '' when read.
const NONE_VALUE = '__none__';

export interface QuickTaskData {
  title: string;
  description?: string;
  /** Left out when nobody picked one: a new task gets the default, and one there is keeps its own. */
  priority?: TaskPriority;
  projectId?: string;
  epicId?: string;
  feature?: string;
  assignees?: string[];
  dueDate?: string;
  estimatedHours?: number;
}

interface QuickTaskModalProps {
  isOpen: boolean;
  onClose: () => void;
  onSubmit: (task: QuickTaskData) => void;
  projects?: Array<{ id: string; name: string }>;
  epics?: Array<{ id: string; name: string; projectId?: string }>;
  defaultProjectId?: string;
  defaultEpicId?: string;
  isSubmitting?: boolean;
}

function Field({
  label,
  htmlFor,
  children,
}: {
  label: string;
  htmlFor: string;
  children: ReactNode;
}) {
  return (
    <div className="min-w-0">
      <label htmlFor={htmlFor} className="mb-1.5 block font-semibold">
        {label}
      </label>
      {children}
    </div>
  );
}

/** One of a list, or none of it. */
function PickOne({
  id,
  label,
  none,
  value,
  options,
  onPick,
}: {
  id: string;
  label: string;
  none: string;
  value: string;
  options: Array<{ id: string; name: string }>;
  onPick: (value: string) => void;
}) {
  return (
    <Select
      value={value || NONE_VALUE}
      onValueChange={picked => onPick(picked === NONE_VALUE ? '' : picked)}
    >
      <SelectTrigger id={id} aria-label={label} className="min-w-0!">
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        <SelectItem value={NONE_VALUE}>{none}</SelectItem>
        {options.map(option => (
          <SelectItem key={option.id} value={option.id}>
            {option.name}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

function PriorityPicker({
  value,
  onPick,
}: {
  value?: TaskPriority;
  onPick: (value: TaskPriority) => void;
}) {
  const name = useId();
  return (
    <fieldset>
      <legend className="mb-1.5 font-semibold">how urgent</legend>
      <div className="flex flex-wrap gap-1">
        {TASK_PRIORITIES.map(priority => (
          <label
            key={priority}
            className="flex min-h-11 flex-[1_1_auto] cursor-pointer items-center justify-center bg-sc-bg-highlight px-1.5 font-semibold transition-colors duration-100 hover:bg-sc-bg-surface has-checked:bg-fill-magenta has-checked:text-fill-ink has-focus-visible:outline-3 has-focus-visible:outline-sc-cyan sm:px-3.5"
          >
            <input
              type="radio"
              name={name}
              value={priority}
              checked={value === priority}
              onChange={() => onPick(priority)}
              className="sr-only"
            />
            {priority}
          </label>
        ))}
      </div>
    </fieldset>
  );
}

function QuickTaskForm({
  onClose,
  onSubmit,
  projects = [],
  epics = [],
  defaultProjectId = '',
  defaultEpicId = '',
  isSubmitting,
}: Omit<QuickTaskModalProps, 'isOpen'>) {
  const id = useId();
  const [title, setTitle] = useState('');
  const [description, setDescription] = useState('');
  const [priority, setPriority] = useState<TaskPriority>();
  const [projectId, setProjectId] = useState(defaultProjectId);
  const [pickedEpicId, setEpicId] = useState(defaultEpicId);
  const [feature, setFeature] = useState('');
  const [people, setPeople] = useState('');
  const [dueDate, setDueDate] = useState('');
  const [hours, setHours] = useState('');
  const [more, setMore] = useState(Boolean(defaultEpicId));

  const projectEpics = epics.filter(epic => !projectId || epic.projectId === projectId);
  // An epic from another project stops counting the moment the project changes.
  const epicId = projectEpics.some(epic => epic.id === pickedEpicId) ? pickedEpicId : '';

  const submit = () => {
    if (!title.trim() || isSubmitting) return;
    const assignees = people
      .split(',')
      .map(person => person.trim())
      .filter(Boolean);
    onSubmit({
      title: title.trim(),
      description: description.trim() || undefined,
      priority,
      projectId: projectId || undefined,
      epicId: epicId || undefined,
      feature: feature.trim() || undefined,
      assignees: assignees.length > 0 ? assignees : undefined,
      dueDate: dueDate || undefined,
      estimatedHours: hours ? Number(hours) : undefined,
    });
  };

  const onKeyDown = (event: KeyboardEvent) => {
    if ((event.metaKey || event.ctrlKey) && event.key === 'Enter') {
      event.preventDefault();
      submit();
    }
  };

  return (
    <form
      onSubmit={event => {
        event.preventDefault();
        submit();
      }}
      onKeyDown={onKeyDown}
      className="flex flex-col gap-6"
    >
      <Input
        value={title}
        onChange={event => setTitle(event.target.value)}
        placeholder="what needs doing?"
        aria-label="Task title"
        autoComplete="off"
        className="min-h-16! text-2xl font-bold font-wide"
      />
      {projects.length > 0 && (
        <Field label="project" htmlFor={`${id}-project`}>
          <PickOne
            id={`${id}-project`}
            label="Project"
            none="no project"
            value={projectId}
            options={projects}
            onPick={setProjectId}
          />
        </Field>
      )}
      <PriorityPicker value={priority} onPick={setPriority} />

      {more && (
        <div className="grid gap-x-4 gap-y-5 sm:grid-cols-2">
          <div className="sm:col-span-2">
            <Field label="what it takes" htmlFor={`${id}-description`}>
              <Textarea
                id={`${id}-description`}
                // Pressing "more" asks to write in it; opening with an epic does not.
                autoFocus={!defaultEpicId}
                rows={3}
                value={description}
                onChange={event => setDescription(event.target.value)}
              />
            </Field>
          </div>
          {projectEpics.length > 0 && (
            <Field label="epic" htmlFor={`${id}-epic`}>
              <PickOne
                id={`${id}-epic`}
                label="Epic"
                none="no epic"
                value={epicId}
                options={projectEpics}
                onPick={setEpicId}
              />
            </Field>
          )}
          <Field label="who has it" htmlFor={`${id}-people`}>
            <Input
              id={`${id}-people`}
              value={people}
              placeholder="commas between names"
              onChange={event => setPeople(event.target.value)}
            />
          </Field>
          <Field label="due" htmlFor={`${id}-due`}>
            <Input
              id={`${id}-due`}
              type="date"
              value={dueDate}
              onChange={event => setDueDate(event.target.value)}
            />
          </Field>
          <Field label="feature" htmlFor={`${id}-feature`}>
            <Input
              id={`${id}-feature`}
              value={feature}
              onChange={event => setFeature(event.target.value)}
            />
          </Field>
          <Field label="hours expected" htmlFor={`${id}-hours`}>
            <Input
              id={`${id}-hours`}
              type="number"
              min="0"
              step="0.5"
              value={hours}
              onChange={event => setHours(event.target.value)}
            />
          </Field>
        </div>
      )}

      <div className="flex flex-wrap gap-1">
        <Button
          type="submit"
          size="lg"
          loading={isSubmitting}
          disabled={!title.trim()}
          className="lowercase"
        >
          Create Task
        </Button>
        <Button
          variant="secondary"
          size="lg"
          aria-expanded={more}
          onClick={() => setMore(open => !open)}
        >
          {more ? 'less' : 'more'}
        </Button>
        <Button variant="ghost" size="lg" onClick={onClose} className="ml-auto max-sm:hidden">
          cancel
        </Button>
      </div>
    </form>
  );
}

/** Making a task: a title is enough, and everything else can wait behind "more". */
export function QuickTaskModal({ isOpen, onClose, ...form }: QuickTaskModalProps) {
  return (
    <Dialog open={isOpen} onOpenChange={open => !open && onClose()}>
      <DialogContent aria-describedby={undefined}>
        <DialogHeader>
          <DialogTitle className="lowercase">Quick Task</DialogTitle>
        </DialogHeader>
        <QuickTaskForm onClose={onClose} {...form} />
      </DialogContent>
    </Dialog>
  );
}

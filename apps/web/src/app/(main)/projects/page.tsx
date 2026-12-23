import type { Metadata } from 'next';
import { Suspense } from 'react';

import { ProjectsSkeleton } from '@/components/projects/projects-skeleton';
import { fetchProjectSummaries, fetchProjects } from '@/lib/api-server';
import { ProjectsContent } from './projects-content';

export const metadata: Metadata = {
  title: 'Projects',
  description: 'What each project needs next',
};

export default async function ProjectsPage() {
  const [projects, projectSummaries] = await Promise.all([
    fetchProjects().catch(() => ({
      mode: 'list',
      entities: [],
      total: 0,
      filters: {},
    })),
    fetchProjectSummaries().catch(() => undefined),
  ]);

  return (
    <Suspense fallback={<ProjectsSkeleton />}>
      <ProjectsContent initialProjects={projects} initialProjectSummaries={projectSummaries} />
    </Suspense>
  );
}

import { redirect } from 'next/navigation';

/** Projects open beside their list, so a project's own address leads there. */
export default async function ProjectPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  redirect(`/projects?id=${encodeURIComponent(id)}`);
}

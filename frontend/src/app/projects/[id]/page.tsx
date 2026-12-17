import { Suspense } from 'react';
import ProjectDetailPage from '@/features/projects/ProjectDetailPage';

type PageProps = {
  params: Promise<{ id: string }>;
};

export default async function Page({ params }: PageProps) {
  const { id } = await params;
  return (
    <Suspense fallback={null}>
      <ProjectDetailPage projectId={decodeURIComponent(id)} />
    </Suspense>
  );
}

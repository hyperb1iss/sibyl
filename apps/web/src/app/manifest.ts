import type { MetadataRoute } from 'next';

export default function manifest(): MetadataRoute.Manifest {
  return {
    name: 'Sibyl',
    short_name: 'Sibyl',
    description: 'Shared memory and tasks for AI coding tools and the people who use them',
    start_url: '/',
    display: 'standalone',
    background_color: '#07050d',
    theme_color: '#07050d',
    icons: [
      {
        src: '/sibyl-icon-192.png',
        sizes: '192x192',
        type: 'image/png',
        purpose: 'maskable',
      },
      {
        src: '/sibyl-icon-512.png',
        sizes: '512x512',
        type: 'image/png',
        purpose: 'maskable',
      },
    ],
  };
}

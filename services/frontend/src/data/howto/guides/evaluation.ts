import type { HowToGuide } from '@/lib/howto'

// Structure only; the copy lives in src/locales/<locale>/howto.json
// under howToGuides.<id> (link labels in the same order as the hrefs).
export const EVALUATION_GUIDES: HowToGuide[] = [
  {
    id: 'bewertungsbogen-upload-format',
    category: 'evaluation',
  },
  {
    id: 'evaluation-methods',
    category: 'evaluation',
    links: ['/how-to#api-keys'],
  },
  {
    id: 'immediate-evaluation',
    category: 'evaluation',
  },
  {
    id: 'batch-evaluation',
    category: 'evaluation',
  },
  {
    id: 'analyses',
    category: 'evaluation',
    requires: 'variantExperiments',
  },
  {
    id: 'korrektur-review',
    category: 'evaluation',
  },
  {
    id: 'grading-release',
    category: 'evaluation',
    links: ['/how-to#korrektur-review', '/settings/notifications'],
  },
  {
    id: 'peer-grading',
    category: 'evaluation',
    links: ['/how-to#korrektur-review'],
  },
  {
    id: 'reports-learning-stats',
    category: 'evaluation',
  },
  {
    id: 'leaderboards',
    category: 'evaluation',
    requires: 'leaderboards',
  },
]

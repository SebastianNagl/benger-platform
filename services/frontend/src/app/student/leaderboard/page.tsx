'use client'

import { FeatureFlagGate } from '@/components/shared/FeatureFlagGate'
import { StudentSlotFallback } from '@/components/student/StudentSlotFallback'
import { useSlot } from '@/lib/extensions/slots'
import { LEADERBOARDS } from '@/lib/featureFlags/platformFlags'

function StudentLeaderboardContent() {
  const StudentLeaderboard = useSlot('StudentLeaderboard')

  if (!StudentLeaderboard) {
    return <StudentSlotFallback />
  }

  // eslint-disable-next-line react-hooks/static-components
  return <StudentLeaderboard />
}

export default function StudentLeaderboardPage() {
  return (
    <FeatureFlagGate flag={LEADERBOARDS}>
      <StudentLeaderboardContent />
    </FeatureFlagGate>
  )
}

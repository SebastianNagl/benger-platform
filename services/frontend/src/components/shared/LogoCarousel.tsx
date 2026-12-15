'use client'

import { Button } from '@/components/shared/Button'
import { Card } from '@/components/shared/Card'
import { useI18n } from '@/contexts/I18nContext'
import { usePrefersReducedMotion } from '@/hooks/usePrefersReducedMotion'
import {
  ChevronLeftIcon,
  ChevronRightIcon,
  PauseIcon,
  PlayIcon,
} from '@heroicons/react/24/outline'
import Image from 'next/image'
import { useCallback, useEffect, useRef, useState } from 'react'

export interface LogoCarouselItem {
  name: string
  /** Path of a local logo file; without one the name is shown as text. */
  logo?: string
}

interface LogoCarouselProps {
  items: LogoCarouselItem[]
  /** Id of the heading that names the carousel. */
  labelledBy: string
  /** Milliseconds between automatic steps. */
  interval?: number
}

/**
 * A row of logo tiles that advances one tile at a time and wraps around.
 *
 * It scrolls natively (swipe, trackpad, arrow keys on the focused row), has
 * previous/next and pause/play buttons, pauses while the pointer or keyboard
 * focus is inside it, and does not move on its own when the viewer prefers
 * reduced motion.
 */
export function LogoCarousel({
  items,
  labelledBy,
  interval = 3000,
}: LogoCarouselProps) {
  const { t } = useI18n()
  const trackRef = useRef<HTMLUListElement>(null)
  const prefersReducedMotion = usePrefersReducedMotion()
  // null until the viewer presses pause/play: then the default follows the
  // reduced-motion preference, also when it changes.
  const [userPlaying, setUserPlaying] = useState<boolean | null>(null)
  const [hovered, setHovered] = useState(false)
  const [focused, setFocused] = useState(false)

  const playing = userPlaying ?? !prefersReducedMotion
  const moving = playing && !hovered && !focused

  const step = useCallback(
    (direction: 1 | -1) => {
      const track = trackRef.current
      if (!track) return
      const behavior: ScrollBehavior = prefersReducedMotion ? 'auto' : 'smooth'
      const first = track.firstElementChild as HTMLElement | null
      const gap = parseFloat(getComputedStyle(track).columnGap) || 0
      const distance = (first?.offsetWidth ?? track.clientWidth) + gap
      const maxScroll = track.scrollWidth - track.clientWidth
      // Small tolerance: scroll positions are fractional on zoomed screens.
      if (direction === 1 && track.scrollLeft >= maxScroll - 2) {
        track.scrollTo({ left: 0, behavior })
      } else if (direction === -1 && track.scrollLeft <= 2) {
        track.scrollTo({ left: maxScroll, behavior })
      } else {
        track.scrollBy({ left: direction * distance, behavior })
      }
    },
    [prefersReducedMotion],
  )

  useEffect(() => {
    if (!moving || items.length < 2) return
    const id = setInterval(() => {
      if (typeof document !== 'undefined' && document.hidden) return
      step(1)
    }, interval)
    return () => clearInterval(id)
  }, [moving, items.length, interval, step])

  if (items.length === 0) return null

  return (
    <div
      role="region"
      aria-roledescription={t('common.carousel.roleDescription')}
      aria-labelledby={labelledBy}
      data-testid="logo-carousel"
      data-moving={moving ? 'true' : 'false'}
      onMouseEnter={() => setHovered(true)}
      onMouseLeave={() => setHovered(false)}
      onFocus={() => setFocused(true)}
      onBlur={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget as Node | null)) {
          setFocused(false)
        }
      }}
    >
      <ul
        ref={trackRef}
        role="list"
        tabIndex={0}
        aria-labelledby={labelledBy}
        className="flex snap-x snap-mandatory scroll-px-1 [scrollbar-width:thin] gap-4 overflow-x-auto p-1 pb-2 focus:outline-none focus-visible:ring-2 focus-visible:ring-emerald-500"
      >
        {items.map((item) => (
          <li key={item.name} className="w-44 shrink-0 snap-start sm:w-52">
            <Card className="flex h-full flex-col items-center gap-3 p-4">
              {item.logo ? (
                <>
                  {/* The logos are made for a white ground; keep it in dark mode. */}
                  <div className="flex h-16 w-full items-center justify-center rounded-md bg-white px-3 py-2">
                    <Image
                      src={item.logo}
                      alt=""
                      width={176}
                      height={48}
                      className="h-full w-full object-contain"
                    />
                  </div>
                  <p className="text-center text-xs text-zinc-600 dark:text-zinc-400">
                    {item.name}
                  </p>
                </>
              ) : (
                <p className="flex h-full min-h-16 items-center text-center text-sm font-semibold text-zinc-900 dark:text-white">
                  {item.name}
                </p>
              )}
            </Card>
          </li>
        ))}
      </ul>
      <div className="mt-3 flex items-center justify-center gap-2">
        <Button
          variant="outline"
          onClick={() => step(-1)}
          aria-label={t('common.carousel.previous')}
          className="w-8 px-0"
        >
          <ChevronLeftIcon className="h-4 w-4" aria-hidden="true" />
        </Button>
        <Button
          variant="outline"
          onClick={() => setUserPlaying(!playing)}
          aria-label={
            playing ? t('common.carousel.pause') : t('common.carousel.play')
          }
          className="w-8 px-0"
        >
          {playing ? (
            <PauseIcon className="h-4 w-4" aria-hidden="true" />
          ) : (
            <PlayIcon className="h-4 w-4" aria-hidden="true" />
          )}
        </Button>
        <Button
          variant="outline"
          onClick={() => step(1)}
          aria-label={t('common.carousel.next')}
          className="w-8 px-0"
        >
          <ChevronRightIcon className="h-4 w-4" aria-hidden="true" />
        </Button>
      </div>
    </div>
  )
}

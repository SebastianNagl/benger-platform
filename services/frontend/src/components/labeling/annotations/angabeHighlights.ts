/**
 * Angabe highlight primitives — shared types, the contrast-color helper, and
 * the segment-based DOM highlight-application algorithm. Extracted verbatim
 * from AngabeModal so the (sizeable, framework-free) overlap-layering logic
 * lives on its own and the modal stays an orchestrator. No behavior change.
 */

export interface HighlightLabel {
  value: string
  background: string
}

export interface Span {
  id: string
  start: number
  end: number
  text: string
  labels: string[]
}

export interface Comment {
  id: string
  type: 'anchored' | 'general'
  start?: number
  end?: number
  spanId?: string
  text: string
  created_at: string
}

export interface AngabeValue {
  spans: Span[]
  comments: Comment[]
}

/**
 * Apply the current spans as nested, semi-transparent highlight wrappers over
 * the rendered markdown inside `container`, layering overlapping spans
 * correctly. The outermost wrapper for each segment gets a click handler that
 * reports the clicked span's id + bounding rect via `onSpanClick`.
 *
 * Pure DOM mutation — moved verbatim out of AngabeModal's useLayoutEffect.
 */
export function applyAngabeHighlights(
  container: HTMLElement,
  spans: Span[],
  labels: HighlightLabel[],
  onSpanClick: (
    spanId: string,
    rect: { top: number; left: number; bottom: number; right: number },
  ) => void,
): void {
  // Clear previous highlights by unwrapping
  container.querySelectorAll('[data-angabe-highlight]').forEach((el) => {
    const parent = el.parentNode
    if (parent) {
      while (el.firstChild) {
        parent.insertBefore(el.firstChild, el)
      }
      parent.removeChild(el)
    }
  })
  container.normalize()

  if (spans.length === 0) return

  // Collect text nodes
  const textNodes: Text[] = []
  const walker = document.createTreeWalker(container, NodeFilter.SHOW_TEXT)
  let tNode: Text | null
  while ((tNode = walker.nextNode() as Text | null)) {
    textNodes.push(tNode)
  }
  if (textNodes.length === 0) return

  // Build text node offset map
  const nodeRanges: { node: Text; start: number; end: number }[] = []
  let cumulative = 0
  for (const tn of textNodes) {
    const len = tn.textContent?.length || 0
    nodeRanges.push({ node: tn, start: cumulative, end: cumulative + len })
    cumulative += len
  }

  // Compute non-overlapping segments — store ALL covering spans (not just topmost)
  const boundaries = new Set<number>()
  for (const span of spans) {
    boundaries.add(span.start)
    boundaries.add(span.end)
  }
  const sortedBounds = [...boundaries].sort((a, b) => a - b)

  interface HlSegment {
    start: number
    end: number
    allSpans: Span[]
  }
  const segments: HlSegment[] = []
  for (let i = 0; i < sortedBounds.length - 1; i++) {
    const segStart = sortedBounds[i]
    const segEnd = sortedBounds[i + 1]
    const covering = spans.filter((s) => s.start <= segStart && s.end >= segEnd)
    if (covering.length > 0) {
      segments.push({ start: segStart, end: segEnd, allSpans: covering })
    }
  }

  if (segments.length === 0) return

  // Apply segments to text nodes (back-to-front)
  for (let ni = nodeRanges.length - 1; ni >= 0; ni--) {
    const nr = nodeRanges[ni]

    const intersecting = segments.filter(
      (s) => s.start < nr.end && s.end > nr.start,
    )
    if (intersecting.length === 0) continue

    const splitPoints = new Set<number>()
    splitPoints.add(0)
    splitPoints.add(nr.node.textContent!.length)
    for (const seg of intersecting) {
      splitPoints.add(Math.max(0, seg.start - nr.start))
      splitPoints.add(Math.min(nr.node.textContent!.length, seg.end - nr.start))
    }
    const sortedPoints = [...splitPoints].sort((a, b) => a - b)

    const frag = document.createDocumentFragment()
    for (let j = 0; j < sortedPoints.length - 1; j++) {
      const pieceStart = sortedPoints[j]
      const pieceEnd = sortedPoints[j + 1]
      if (pieceStart >= pieceEnd) continue

      const pieceText = nr.node.textContent!.substring(pieceStart, pieceEnd)
      const absStart = nr.start + pieceStart
      const absEnd = nr.start + pieceEnd

      const coveringSeg = segments.find(
        (s) => s.start <= absStart && s.end >= absEnd,
      )

      if (coveringSeg) {
        // Build nested wrappers: one per covering span, innermost = first span
        let content: Node = document.createTextNode(pieceText)

        for (let si = 0; si < coveringSeg.allSpans.length; si++) {
          const span = coveringSeg.allSpans[si]
          const labelConfig = labels.find((l) => span.labels.includes(l.value))
          const bgColor = labelConfig?.background || '#fef08a'
          const isOutermost = si === coveringSeg.allSpans.length - 1

          const wrapper = document.createElement('span')
          wrapper.setAttribute('data-angabe-highlight', span.id)
          wrapper.style.backgroundColor = bgColor + '40' // 25% opacity for layering
          if (isOutermost) {
            // Only outermost gets visible border to avoid stacking
            wrapper.style.borderBottom = `2px solid ${bgColor}`
            wrapper.style.borderRadius = '2px'
            wrapper.style.paddingLeft = '1px'
            wrapper.style.paddingRight = '1px'
          }
          wrapper.style.cursor = 'pointer'

          // Tooltip shows all labels
          const allLabels = coveringSeg.allSpans
            .map((s) => s.labels.join(', '))
            .join(' + ')
          wrapper.title = allLabels

          wrapper.appendChild(content)
          content = wrapper
        }

        // Click handler on outermost: select the span and show popover
        const outermostSpan =
          coveringSeg.allSpans[coveringSeg.allSpans.length - 1]
        ;(content as HTMLElement).addEventListener('click', (e) => {
          e.stopPropagation()
          const el = e.currentTarget as HTMLElement
          const rect = el.getBoundingClientRect()
          onSpanClick(outermostSpan.id, {
            top: rect.top,
            left: rect.left,
            bottom: rect.bottom,
            right: rect.right,
          })
        })

        frag.appendChild(content)
      } else {
        frag.appendChild(document.createTextNode(pieceText))
      }
    }

    if (nr.node.parentNode) {
      nr.node.parentNode.replaceChild(frag, nr.node)
    }
  }
}

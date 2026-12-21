'use client'

import {
  createAutocomplete,
  type AutocompleteApi,
  type AutocompleteCollection,
  type AutocompleteState,
} from '@algolia/autocomplete-core'
import { Dialog, DialogBackdrop, DialogPanel } from '@headlessui/react'
import clsx from 'clsx'
import { usePathname, useRouter, useSearchParams } from 'next/navigation'
import {
  Fragment,
  Suspense,
  forwardRef,
  useCallback,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
} from 'react'
import Highlighter from 'react-highlight-words'

import { navigation } from '@/components/layout/Navigation'
import { SearchIcon } from '@/components/shared/SearchIcon'
import { useAuth } from '@/contexts/AuthContext'
import { useI18n } from '@/contexts/I18nContext'
import { usePublicApiEnabled } from '@/hooks/usePublicApiEnabled'
import { projectsAPI } from '@/lib/api/projects'
import { useFeatureFlagStatus } from '@/lib/featureFlags'
import {
  BUG_REPORTS,
  LEADERBOARDS,
  VARIANT_EXPERIMENTS,
} from '@/lib/featureFlags/platformFlags'
import { useHowToGuides } from '@/lib/howto'
import { buildSearchIndex, rankSearchResults } from '@/lib/search'
import type { Project } from '@/types/labelStudio'
import { type Result } from '@/types/search'
import { useMobileNavigationStore } from '../layout/MobileNavigation'

type EmptyObject = Record<string, never>

type Autocomplete = AutocompleteApi<
  Result,
  React.SyntheticEvent,
  React.MouseEvent,
  React.KeyboardEvent
>

function useAutocomplete({ onNavigate }: { onNavigate: () => void }) {
  let id = useId()
  let router = useRouter()
  const { user, organizations } = useAuth()
  const { t, locale, isReady } = useI18n()
  let [autocompleteState, setAutocompleteState] = useState<
    AutocompleteState<Result> | EmptyObject
  >({})

  // State for real-time project search
  const [projectResults, setProjectResults] = useState<Result[]>([])
  const searchTimeoutRef = useRef<NodeJS.Timeout | null>(null)
  // The query the latest project search belongs to. A response for any
  // other query (typed over, or the dialog was closed meanwhile) is dropped.
  const latestQueryRef = useRef('')

  function navigate({ itemUrl }: { itemUrl?: string }) {
    if (!itemUrl || typeof itemUrl !== 'string') {
      console.warn('Invalid navigation URL:', itemUrl)
      return
    }

    try {
      router.push(itemUrl)
      onNavigate()
    } catch (error) {
      console.error('Navigation failed:', error)
    }
  }

  // Every registered how-to guide is searchable; the hook re-renders when
  // the extended package registers its guides after initial load.
  const guides = useHowToGuides()
  const publicApi = usePublicApiEnabled() === true
  const leaderboards = useFeatureFlagStatus(LEADERBOARDS) !== 'off'
  const bugReports = useFeatureFlagStatus(BUG_REPORTS) === 'on'
  const variantExperiments = useFeatureFlagStatus(VARIANT_EXPERIMENTS) === 'on'

  // Get localized search results: the static pages (roles applied), the
  // sections of the content pages and the how-to guides; see lib/search.
  const getLocalizedResults = useCallback(() => {
    // Wait for translations to be ready to avoid displaying raw translation keys
    if (!isReady) {
      return []
    }
    return buildSearchIndex({
      locale,
      user,
      organizations,
      guides,
      publicApi,
      leaderboards,
      bugReports,
      variantExperiments,
    })
    // t: new identity after an extension registers copy, so the index is
    // rebuilt from the updated catalog.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    t,
    locale,
    user,
    organizations,
    isReady,
    guides,
    publicApi,
    leaderboards,
    bugReports,
    variantExperiments,
  ])

  // Memoize the localized results to prevent unnecessary re-translations
  const localizedResults = useMemo(() => {
    return getLocalizedResults()
  }, [getLocalizedResults])

  // Use a ref to provide current localizedResults to autocomplete getSources
  // This avoids stale closure issues when translations or guides load after initial render
  const localizedResultsRef = useRef(localizedResults)
  useEffect(() => {
    localizedResultsRef.current = localizedResults
  }, [localizedResults])

  // Ref for project results to avoid stale closures in autocomplete
  const projectResultsRef = useRef<Result[]>([])
  // Ref to store autocomplete instance for triggering refresh
  const autocompleteRef = useRef<Autocomplete | null>(null)

  useEffect(() => {
    projectResultsRef.current = projectResults
    // Trigger autocomplete refresh when project results arrive
    if (autocompleteRef.current && projectResults.length > 0) {
      autocompleteRef.current.refresh()
    }
  }, [projectResults])

  // Debounced project search function
  const searchProjects = useCallback(
    async (query: string) => {
      if (!query || query.trim().length < 2 || !user) {
        setProjectResults([])
        return
      }

      try {
        const response = await projectsAPI.list(1, 10, query.trim(), false)
        if (latestQueryRef.current !== query) {
          return
        }
        // A result is a place to go: a project that has not opened to the
        // user yet (locked) is not one.
        const results: Result[] = response.items
          .filter((project: Project) => !project.locked)
          .map((project: Project) => ({
            url: `/projects/${project.id}`,
            title: project.title,
            description:
              project.description || t('search.pages.projects.noDescription'),
            category: t('search.categories.projectsAndData'),
          }))
        setProjectResults(results)
      } catch (error) {
        if (latestQueryRef.current !== query) {
          return
        }
        console.error('Project search failed:', error)
        setProjectResults([])
      }
    },
    [user, t],
  )

  let [autocomplete] = useState<Autocomplete>(() => {
    const instance = createAutocomplete<
      Result,
      React.SyntheticEvent,
      React.MouseEvent,
      React.KeyboardEvent
    >({
      id,
      placeholder: '',
      defaultActiveItemId: 0,
      onStateChange({ state }) {
        setAutocompleteState(state)
        latestQueryRef.current = state.query
        // Trigger debounced project search when query changes
        if (searchTimeoutRef.current) {
          clearTimeout(searchTimeoutRef.current)
        }
        if (state.query && state.query.length >= 2) {
          searchTimeoutRef.current = setTimeout(() => {
            searchProjects(state.query)
          }, 300)
        } else {
          setProjectResults([])
        }
      },
      shouldPanelOpen({ state }) {
        return state.query !== ''
      },
      navigator: {
        navigate,
      },
      getSources({ query }) {
        return Promise.resolve([
          {
            sourceId: 'documentation',
            getItems() {
              try {
                if (!query || typeof query !== 'string') {
                  return []
                }

                const trimmedQuery = query.trim()
                if (trimmedQuery.length === 0) {
                  return []
                }

                // Combine static pages with dynamic project results
                const allMockResults = [
                  ...localizedResultsRef.current,
                  ...projectResultsRef.current,
                ]

                // Cross-language expansion, multi-field scoring (title,
                // description, category, url, keywords) and role filtering
                // happen in lib/search; superadmin-only pages are never in
                // the index for other users.
                return rankSearchResults(allMockResults, trimmedQuery, 8)
              } catch (error) {
                console.error('Search error:', error)
                // Return graceful fallback results from ref
                return localizedResultsRef.current.slice(0, 3)
              }
            },
            getItemUrl({ item }) {
              if (!item || !item.url || typeof item.url !== 'string') {
                console.warn('Invalid search result item:', item)
                return '#'
              }

              try {
                const url = item.url.trim()
                if (!url.startsWith('/') && !url.startsWith('http')) {
                  console.warn('Invalid URL format:', url)
                  return '#'
                }
                return url
              } catch (error) {
                console.error('URL validation error:', error)
                return '#'
              }
            },
            onSelect: navigate,
          },
        ])
      },
    })
    // Store instance in ref for triggering refresh
    autocompleteRef.current = instance
    return instance
  })

  return { autocomplete, autocompleteState }
}

function NoResultsIcon(props: React.ComponentPropsWithoutRef<'svg'>) {
  return (
    <svg viewBox="0 0 20 20" fill="none" aria-hidden="true" {...props}>
      <path
        strokeLinecap="round"
        strokeLinejoin="round"
        d="M12.01 12a4.237 4.237 0 0 0 1.24-3c0-.62-.132-1.207-.37-1.738M12.01 12A4.237 4.237 0 0 1 9 13.25c-.635 0-1.237-.14-1.777-.388M12.01 12l3.24 3.25m-3.715-9.661a4.25 4.25 0 0 0-5.975 5.908M4.5 15.5l11-11"
      />
    </svg>
  )
}

function LoadingIcon(props: React.ComponentPropsWithoutRef<'svg'>) {
  let id = useId()

  return (
    <svg viewBox="0 0 20 20" fill="none" aria-hidden="true" {...props}>
      <circle cx="10" cy="10" r="5.5" strokeLinejoin="round" />
      <path
        stroke={`url(#${id})`}
        strokeLinecap="round"
        strokeLinejoin="round"
        d="M15.5 10a5.5 5.5 0 1 0-5.5 5.5"
      />
      <defs>
        <linearGradient
          id={id}
          x1="13"
          x2="9.5"
          y1="9"
          y2="15"
          gradientUnits="userSpaceOnUse"
        >
          <stop stopColor="currentColor" />
          <stop offset="1" stopColor="currentColor" stopOpacity="0" />
        </linearGradient>
      </defs>
    </svg>
  )
}

function HighlightQuery({ text, query }: { text: string; query: string }) {
  return (
    <Highlighter
      highlightClassName="underline bg-transparent text-emerald-500 dark:text-emerald-400"
      searchWords={[query]}
      autoEscape={true}
      textToHighlight={text}
    />
  )
}

function SearchResult({
  result,
  resultIndex,
  autocomplete,
  collection,
  query,
}: {
  result: Result
  resultIndex: number
  autocomplete: Autocomplete
  collection: AutocompleteCollection<Result>
  query: string
}) {
  let id = useId()
  const { t } = useI18n()

  const sectionTitleKey = navigation.find((section) =>
    section.links.find(
      (link) => result.url && link.href === result.url.split('#')[0],
    ),
  )?.title
  let sectionTitle = sectionTitleKey ? t(sectionTitleKey) : undefined
  let hierarchy = [sectionTitle, result.pageTitle].filter(
    (x): x is string => typeof x === 'string',
  )

  // Category from the search result (plus the page a section belongs to),
  // else the navigation hierarchy.
  let category = result.category || sectionTitle
  let displayHierarchy = category
    ? [category, result.pageTitle].filter(
        (x): x is string => typeof x === 'string' && x !== '',
      )
    : hierarchy

  return (
    <li
      className={clsx(
        'group block cursor-default px-4 py-3 hover:bg-zinc-50 aria-selected:bg-zinc-50 dark:hover:bg-zinc-700/30 dark:aria-selected:bg-zinc-700/50',
        resultIndex > 0 && 'border-t border-zinc-100 dark:border-zinc-700',
      )}
      aria-labelledby={`${id}-hierarchy ${id}-title`}
      {...autocomplete.getItemProps({
        item: result,
        source: collection.source,
      })}
    >
      <div
        id={`${id}-title`}
        aria-hidden="true"
        className="text-sm font-medium text-zinc-900 group-aria-selected:text-emerald-500 dark:text-white dark:group-aria-selected:text-emerald-400"
      >
        <HighlightQuery text={result.title} query={query} />
      </div>
      {result.description && (
        <div className="mt-1 line-clamp-2 text-xs text-zinc-600 dark:text-zinc-400">
          <HighlightQuery text={result.description} query={query} />
        </div>
      )}
      {displayHierarchy.length > 0 && (
        <div
          id={`${id}-hierarchy`}
          aria-hidden="true"
          className="mt-1 truncate text-2xs whitespace-nowrap text-zinc-500 dark:text-zinc-400"
        >
          {displayHierarchy.map((item, itemIndex, items) => (
            <Fragment key={itemIndex}>
              <HighlightQuery text={item} query={query} />
              <span
                className={
                  itemIndex === items.length - 1
                    ? 'sr-only'
                    : 'mx-2 text-zinc-300 dark:text-zinc-600'
                }
              >
                /
              </span>
            </Fragment>
          ))}
        </div>
      )}
    </li>
  )
}

function SearchResults({
  autocomplete,
  query,
  collection,
}: {
  autocomplete: Autocomplete
  query: string
  collection: AutocompleteCollection<Result>
}) {
  const { t } = useI18n()

  if (!collection || !collection.items || collection.items.length === 0) {
    return (
      <div className="p-6 text-center">
        <NoResultsIcon className="mx-auto h-5 w-5 stroke-zinc-900 dark:stroke-zinc-400" />
        <p className="mt-2 text-xs text-zinc-700 dark:text-zinc-300">
          {t('search.noResults')}{' '}
          <strong className="font-semibold wrap-break-word text-zinc-900 dark:text-white">
            &lsquo;{query}&rsquo;
          </strong>
          . {t('search.tryAgain')}
        </p>
      </div>
    )
  }

  return (
    <ul {...autocomplete.getListProps()}>
      {collection.items.map((result, resultIndex) => (
        <SearchResult
          key={result.url}
          result={result}
          resultIndex={resultIndex}
          autocomplete={autocomplete}
          collection={collection}
          query={query}
        />
      ))}
    </ul>
  )
}

const SearchInput = forwardRef<
  React.ElementRef<'input'>,
  {
    autocomplete: Autocomplete
    autocompleteState: AutocompleteState<Result> | EmptyObject
    onClose: () => void
  }
>(function SearchInput({ autocomplete, autocompleteState, onClose }, inputRef) {
  const { t } = useI18n()
  let inputProps = autocomplete.getInputProps({ inputElement: null })

  return (
    <div className="group relative flex h-12">
      <SearchIcon className="pointer-events-none absolute top-0 left-3 h-full w-5 stroke-zinc-500 dark:stroke-zinc-400" />
      <input
        ref={inputRef}
        data-autofocus
        className={clsx(
          'flex-auto appearance-none bg-transparent pl-10 text-zinc-900 outline-hidden placeholder:text-zinc-500 focus:w-full focus:flex-none sm:text-sm dark:text-white dark:placeholder:text-zinc-400 [&::-webkit-search-cancel-button]:hidden [&::-webkit-search-decoration]:hidden [&::-webkit-search-results-button]:hidden [&::-webkit-search-results-decoration]:hidden',
          autocompleteState.status === 'stalled' ? 'pr-11' : 'pr-4',
        )}
        {...inputProps}
        placeholder={inputProps.placeholder || t('search.placeholder')}
        onKeyDown={(event) => {
          // Escape closes the whole search in one press, whatever the query
          // or results. Autocomplete's own Escape handling (hide the
          // results, then clear the query) calls preventDefault, which the
          // Dialog treats as "already handled" and so never closes. An
          // Escape that ends an IME composition stays with the input.
          if (event.key === 'Escape' && !event.nativeEvent.isComposing) {
            event.preventDefault()
            onClose()
          } else {
            inputProps.onKeyDown(event)
          }
        }}
      />
      {autocompleteState.status === 'stalled' && (
        <div className="absolute inset-y-0 right-3 flex items-center">
          <LoadingIcon className="h-5 w-5 animate-spin stroke-zinc-200 text-zinc-900 dark:stroke-zinc-800 dark:text-emerald-400" />
        </div>
      )}
    </div>
  )
})

function SearchDialog({
  open,
  setOpen,
  className,
  onNavigate = () => {},
}: {
  open: boolean
  setOpen: (open: boolean) => void
  className?: string
  onNavigate?: () => void
}) {
  let formRef = useRef<React.ElementRef<'form'>>(null)
  let panelRef = useRef<React.ElementRef<'div'>>(null)
  let inputRef = useRef<React.ElementRef<typeof SearchInput>>(null)
  let { autocomplete, autocompleteState } = useAutocomplete({
    onNavigate() {
      onNavigate()
      close()
    },
  })
  let pathname = usePathname()
  let searchParams = useSearchParams()

  // Every way out (Escape, Cmd/Ctrl+K, a click outside, picking a result)
  // ends the search: the query, its results and any pending project search
  // are dropped, so the next open starts empty. The Dialog then returns
  // focus to whatever had it before the search opened.
  function close() {
    setOpen(false)
    autocomplete.setQuery('')
    autocomplete.setIsOpen(false)
  }

  let closeRef = useRef(close)
  let toggleRef = useRef(() => {})
  useEffect(() => {
    closeRef.current = close
    toggleRef.current = open ? close : () => setOpen(true)
  })

  useEffect(() => {
    closeRef.current()
  }, [pathname, searchParams])

  // Cmd+K (macOS) / Ctrl+K toggles the search: it opens when closed and
  // closes when open.
  useEffect(() => {
    function onKeyDown(event: KeyboardEvent) {
      if (
        (event.metaKey || event.ctrlKey) &&
        !event.altKey &&
        !event.shiftKey &&
        typeof event.key === 'string' &&
        event.key.toLowerCase() === 'k'
      ) {
        event.preventDefault()
        if (!event.repeat) {
          toggleRef.current()
        }
      }
    }

    window.addEventListener('keydown', onKeyDown)

    return () => {
      window.removeEventListener('keydown', onKeyDown)
    }
  }, [])

  // The search fades in when it opens but closes at once: with a closing
  // transition the Dialog stays mounted (invisible, holding focus and
  // blocking the page) until the transition ends, so a key typed right
  // after Escape or Cmd/Ctrl+K would land in the hidden search. The enter
  // fade uses CSS @starting-style, so the Dialog has no transition to wait
  // for and unmounts in the same update that closes it.
  return (
    <Dialog
      open={open}
      onClose={close}
      className={clsx('fixed inset-0 z-50', className)}
    >
      <DialogBackdrop className="fixed inset-0 bg-black/30 backdrop-blur-xs transition-opacity duration-300 ease-out dark:bg-black/50 starting:opacity-0" />

      <div className="fixed inset-0 overflow-y-auto px-4 py-4 sm:px-6 sm:py-20 md:py-32 lg:px-8 lg:py-[15vh]">
        <DialogPanel className="mx-auto transform-gpu overflow-hidden rounded-2xl bg-zinc-50 shadow-xl ring-1 ring-zinc-900/7.5 transition duration-300 ease-out sm:max-w-xl dark:bg-zinc-800 dark:ring-zinc-800 starting:scale-95 starting:opacity-0">
          <div {...autocomplete.getRootProps({})}>
            <form
              ref={formRef}
              {...autocomplete.getFormProps({
                // eslint-disable-next-line react-hooks/refs -- Required by autocomplete library API
                inputElement: inputRef.current,
              })}
            >
              <SearchInput
                ref={inputRef}
                autocomplete={autocomplete}
                autocompleteState={autocompleteState}
                onClose={close}
              />
              <div
                ref={panelRef}
                className="border-t border-zinc-200 bg-white empty:hidden dark:border-zinc-100/5 dark:bg-zinc-800/90"
                {...autocomplete.getPanelProps({})}
              >
                {autocompleteState.isOpen && (
                  <SearchResults
                    autocomplete={autocomplete}
                    query={autocompleteState.query}
                    collection={autocompleteState.collections[0]}
                  />
                )}
              </div>
            </form>
          </div>
        </DialogPanel>
      </div>
    </Dialog>
  )
}

function useSearchProps() {
  let buttonRef = useRef<React.ElementRef<'button'>>(null)
  let [open, setOpen] = useState(false)

  return {
    buttonProps: {
      ref: buttonRef,
      onClick() {
        setOpen(true)
      },
    },
    dialogProps: {
      open,
      setOpen: useCallback(
        (open: boolean) => {
          let { width = 0, height = 0 } =
            buttonRef.current?.getBoundingClientRect() ?? {}
          if (!open || (width !== 0 && height !== 0)) {
            setOpen(open)
          }
        },
        [setOpen],
      ),
    },
  }
}

export function Search() {
  const { t } = useI18n()
  // Use lazy initializer for platform detection
  let [modifierKey] = useState<string | undefined>(() => {
    if (typeof navigator === 'undefined') return undefined
    return /(Mac|iPhone|iPod|iPad)/i.test(navigator.platform) ? '⌘' : 'Ctrl '
  })
  let { buttonProps, dialogProps } = useSearchProps()

  return (
    <div className="hidden w-full lg:block">
      <button
        type="button"
        className="hidden h-8 w-full items-center gap-2 rounded-full bg-white pr-3 pl-2 text-sm text-zinc-500 ring-1 ring-zinc-900/10 transition hover:ring-zinc-900/20 lg:flex dark:bg-white/5 dark:text-zinc-400 dark:ring-white/10 dark:ring-inset dark:hover:ring-white/20"
        {...buttonProps}
      >
        <SearchIcon className="h-5 w-5 stroke-current" />
        {t('search.placeholder')}
        <kbd className="ml-auto text-2xs text-zinc-400 dark:text-zinc-500">
          <kbd className="font-sans">{modifierKey}</kbd>
          <kbd className="font-sans">K</kbd>
        </kbd>
      </button>
      <Suspense fallback={null}>
        <SearchDialog className="hidden lg:block" {...dialogProps} />
      </Suspense>
    </div>
  )
}

export function MobileSearch() {
  const { t } = useI18n()
  let { close } = useMobileNavigationStore()
  let { buttonProps, dialogProps } = useSearchProps()

  return (
    <div className="contents lg:hidden">
      <button
        type="button"
        className="relative flex size-6 items-center justify-center rounded-md transition hover:bg-zinc-900/5 lg:hidden dark:hover:bg-white/5"
        aria-label={t('search.placeholder')}
        {...buttonProps}
      >
        <span className="absolute size-12 pointer-fine:hidden" />
        <SearchIcon className="h-5 w-5 stroke-zinc-900 dark:stroke-white" />
      </button>
      <Suspense fallback={null}>
        <SearchDialog
          className="lg:hidden"
          onNavigate={close}
          {...dialogProps}
        />
      </Suspense>
    </div>
  )
}

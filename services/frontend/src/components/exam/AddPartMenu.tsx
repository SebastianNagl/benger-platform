'use client'

import { Menu } from '@headlessui/react'
import { PlusIcon } from '@heroicons/react/24/outline'

import { Button } from '@/components/shared/Button'
import { useI18n } from '@/contexts/I18nContext'

import type { ExamPartDef } from '@/lib/exam/examParts'

interface AddPartMenuProps {
  /** Optional parts not yet added as pills. */
  available: ExamPartDef[]
  onAdd: (key: string) => void
}

/**
 * The "+" pill: a Headless UI Menu (safe inside a Dialog — only nested
 * Dialogs break outside-click) listing the optional parts that can still be
 * added, each with a one-line description. Hidden when nothing is left.
 */
export function AddPartMenu({ available, onAdd }: AddPartMenuProps) {
  const { t } = useI18n()
  if (available.length === 0) return null

  return (
    <Menu as="div" className="relative inline-block">
      <Menu.Button
        as={Button}
        variant="outline"
        className="gap-1.5"
        data-testid="exam-part-add"
      >
        <PlusIcon className="h-4 w-4" />
        {t('student.exam.create.parts.add')}
      </Menu.Button>
      {/* The look of the shared floating lists (the Select list): ring, no border. */}
      <Menu.Items className="absolute left-0 z-10 mt-2 w-80 origin-top-left rounded-lg bg-white p-1 shadow-lg ring-1 ring-black/5 focus:outline-none dark:bg-zinc-800 dark:ring-white/10">
        {available.map((def) => (
          <Menu.Item key={def.key}>
            {({ active }) => (
              <button
                type="button"
                onClick={() => onAdd(def.key)}
                className={`w-full rounded-md px-3 py-2 text-left ${
                  active ? 'bg-zinc-100 dark:bg-zinc-700' : ''
                }`}
                data-testid={`exam-part-add-${def.key}`}
              >
                <span className="block text-sm font-medium text-zinc-800 dark:text-zinc-200">
                  {t(def.labelKey)}
                </span>
                <span className="block text-xs text-zinc-500 dark:text-zinc-400">
                  {t(def.descriptionKey)}
                </span>
              </button>
            )}
          </Menu.Item>
        ))}
      </Menu.Items>
    </Menu>
  )
}

export default AddPartMenu

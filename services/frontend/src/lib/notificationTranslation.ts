import type { Notification } from '@/components/layout/NotificationDropdown'

type TFunction = (key: string, variables?: Record<string, any>) => any

/**
 * Given a notification and the i18n t() function, return the translated
 * title and message. Falls back to the raw DB strings for unknown types.
 *
 * The catalog is `notifications.content.<key>`, where the key is the
 * notification's type unless `data.text_key` names another entry (one type
 * covering two events). An entry's optional `extras`, ordered
 * `[dataKey, sentence]` pairs, append each sentence whose data value is
 * set. An entry's optional `fallbackTitle`, a title without placeholders,
 * stands in when the data cannot fill the title (rows written before the
 * caller sent `project_title`). The backend writes the stored text from the
 * same catalog (`services/shared/notification_texts.py`).
 */
export function getTranslatedNotification(
  t: TFunction,
  notification: Notification,
): { title: string; message: string } {
  const { type, data, title: rawTitle, message: rawMessage } = notification
  const d = normalizeData(type, data || {})
  const entry = `notifications.content.${
    typeof d.text_key === 'string' && d.text_key ? d.text_key : type
  }`

  const titleKey = `${entry}.title`
  const messageKey = `${entry}.message`
  const translatedTitle = t(titleKey, d)
  const translatedMessage = withExtras(
    t(messageKey, d),
    t(`${entry}.extras`),
    d,
  )

  // An unknown type (the key comes back as-is) or unresolved {variable}
  // placeholders fall back to the raw DB text, which is always meaningful
  // (avoids showing a raw key or a literal "{task_name}").
  const hasUnresolved = (s: string) =>
    /\{\w+\}/.test(s) || s === titleKey || s === messageKey

  const fallbackKey = `${entry}.fallbackTitle`
  const fallbackTitle = t(fallbackKey, d)
  const resolved = (s: unknown): s is string =>
    typeof s === 'string' && !hasUnresolved(s) && s !== fallbackKey

  return {
    title: resolved(translatedTitle)
      ? translatedTitle
      : resolved(fallbackTitle)
        ? fallbackTitle
        : rawTitle,
    message:
      typeof translatedMessage === 'string' && !hasUnresolved(translatedMessage)
        ? translatedMessage
        : rawMessage,
  }
}

function isSet(value: unknown): boolean {
  return (
    value !== undefined &&
    value !== null &&
    value !== '' &&
    value !== 0 &&
    value !== false
  )
}

/** The message plus each extra sentence whose data value is set. */
function withExtras(
  message: unknown,
  extras: unknown,
  d: Record<string, any>,
): unknown {
  if (typeof message !== 'string' || !Array.isArray(extras)) return message
  let text = message
  for (const pair of extras) {
    if (!Array.isArray(pair) || pair.length !== 2) continue
    const [key, sentence] = pair
    if (typeof sentence !== 'string' || !isSet(d[key])) continue
    text += sentence.replace(/\{(\w+)\}/g, (match: string, name: string) =>
      isSet(d[name]) || d[name] === 0 ? String(d[name]) : match,
    )
  }
  return text
}

/**
 * Normalize notification data to match the variable names used in
 * translation templates. The backend uses different key names
 * depending on which code path created the notification.
 */
function normalizeData(
  type: string,
  data: Record<string, any>,
): Record<string, any> {
  const d = { ...data }

  if (type === 'project_deleted') {
    if (!d.deleted_by_username && d.deleted_by) {
      d.deleted_by_username = d.deleted_by
    }
  }

  if (type === 'project_archived') {
    if (!d.archived_by_username && d.archived_by) {
      d.archived_by_username = d.archived_by
    }
  }

  if (type === 'data_import_success') {
    if (!d.imported_items_count && d.task_count) {
      d.imported_items_count = d.task_count
    }
    if (!d.imported_by_username && d.imported_by) {
      d.imported_by_username = d.imported_by
    }
  }

  if (type === 'labeling_config_updated') {
    if (!d.updated_by_username && d.updated_by) {
      d.updated_by_username = d.updated_by
    }
  }

  return d
}

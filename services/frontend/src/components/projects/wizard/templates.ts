/**
 * Labeling templates of the creation wizard that live outside the wizard
 * component: the exam template, and how registered templates join the
 * built-in ones.
 */

import {
  getRegisteredWizardTemplates,
  type RegisteredWizardTemplate,
} from '@/lib/extensions/wizardTemplates'

import type { LabelingTemplate } from './types'

export type WizardTemplate = LabelingTemplate & { jurisdictions?: string[] }

/** The exam template, the one a project of kind `exam` starts from. */
export const EXAM_SOLVING_TEMPLATE_ID = 'exam-solving'

/**
 * A written exam (the exam answer tags, `shared/exam_answer.py`): the case
 * text bound to `$sachverhalt`, with the optional Bearbeitervermerk and
 * Zusatzmaterial shown as read-only sections inside it (separate task-data
 * fields, so highlight offsets anchor to the pure case text), then notes,
 * the outline and the solution, which is graded.
 */
export const EXAM_SOLVING_LABEL_CONFIG = `<View>
  <Header value="Angabe"/>
  <Angabe name="angabe" value="$sachverhalt" toName="sachverhalt"
          bearbeitervermerk="$bearbeitervermerk"
          zusatzmaterial="$zusatzmaterial"
          linkedTo="gliederung">
    <Label value="Wichtig" background="#fef08a"/>
    <Label value="Problematisch" background="#fca5a5"/>
    <Label value="Zu prüfen" background="#fed7aa"/>
    <Label value="Begründung" background="#bbf7d0"/>
    <Label value="Norm" background="#bfdbfe"/>
    <Label value="Sonstiges" background="#e9d5ff"/>
  </Angabe>

  <Header value="Notizen"/>
  <Notizen name="notizen" toName="sachverhalt"
           placeholder="Eigene Notizen und Anmerkungen..."/>

  <Header value="Gliederung"/>
  <Gliederung name="gliederung" toName="sachverhalt"
              placeholder="A. Anspruch des X gegen Y..."
              required="true"/>

  <Header value="Lösung"/>
  <Loesung name="loesung" toName="sachverhalt"
           linkedTo="gliederung"
           placeholder="A. Anspruch des X gegen Y auf Schadensersatz..."
           required="true"/>
</View>`

/**
 * The built-in templates followed by the registered ones (names resolved
 * through `t`). A registered template with the id of a built-in one takes
 * its place (an overlay that ships its own version of a template); the
 * others follow in registration order.
 */
export function withRegisteredTemplates(
  builtIns: WizardTemplate[],
  t: (key: string) => string,
): WizardTemplate[] {
  const registered: WizardTemplate[] = getRegisteredWizardTemplates().map(
    (r: RegisteredWizardTemplate) => ({
      ...r,
      name: t(r.nameKey),
      description: t(r.descriptionKey),
    }),
  )
  const byId = new Map(registered.map((r) => [r.id, r]))
  const builtInIds = new Set(builtIns.map((b) => b.id))
  return [
    ...builtIns.map((b) => byId.get(b.id) ?? b),
    ...registered.filter((r) => !builtInIds.has(r.id)),
  ]
}

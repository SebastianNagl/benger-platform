'use client'

import {
  isResearchConsentMissing,
  LEGAL_EXPERTISE_LEVELS,
  LegalBackgroundFields,
  legalBackgroundPayload,
  RESEARCH_CONSENT_SLOT,
  researchConsentPayload,
} from '@/components/auth/SignupProfileFields'
import { VertretbarMarkIcon } from '@/components/brand/VertretbarMark'
import { LanguageSwitcher, ThemeToggle } from '@/components/layout'
import { Alert } from '@/components/shared/Alert'
import { Button } from '@/components/shared/Button'
import { Input } from '@/components/shared/Input'
import { LikertScale } from '@/components/shared/LikertScale'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/shared/Select'
import { useAuth } from '@/contexts/AuthContext'
import { useI18n } from '@/contexts/I18nContext'
import { rateLimitMessage } from '@/lib/api/errors'
import {
  inviteLinksAPI,
  inviteLinkUnavailableReason,
  type InviteLinkPublic,
  type InviteLinkUnavailableReason,
} from '@/lib/api/inviteLinks'
import { signupAPI } from '@/lib/api/signup'
import { MIN_PASSWORD_LENGTH } from '@/lib/auth/passwordPolicy'
import { useExtensionsSettled } from '@/lib/extensions'
import { useSlot } from '@/lib/extensions/slots'
import { useFeatureFlagsReady } from '@/lib/featureFlags'
import { getHostBrandName, isStudentLockedHost } from '@/lib/utils/subdomain'
import { authRedirect } from '@/utils/authRedirect'
import { CheckCircleIcon } from '@heroicons/react/24/outline'
import Link from 'next/link'
import { useRouter } from 'next/navigation'
import { Suspense, useEffect, useLayoutEffect, useState } from 'react'

const TOTAL_STEPS = 5

// The API's signup answer for an address that already has an account. The
// page then points to "Forgot password": resetting the password also
// verifies the address, so it is the way back into that account.
const EMAIL_TAKEN_DETAIL = 'Email already registered'
// The same answer for a username that is taken.
const USERNAME_TAKEN_DETAIL = 'Username already registered'

// How long the "account created" screen stays up after an invitation signup
// before we hand over to the login page.
const INVITED_SUCCESS_REDIRECT_MS = 3000

function getExpertiseIndex(level: string): number {
  return LEGAL_EXPERTISE_LEVELS.findIndex((l) => l.value === level)
}

const PSYCHOMETRIC_ITEM_KEYS = ['item_1', 'item_2', 'item_3', 'item_4']

// A psychometric scale (ATI-S / PTT-A / KI) is only submitted when complete —
// all four items rated. The backend rejects partial/empty score objects
// (it requires exactly item_1..item_4), and these scales are optional now, so
// an incomplete one is omitted entirely (stored as NULL).
function completeScaleOrUndefined(
  scores: Record<string, number>,
): Record<string, number> | undefined {
  return PSYCHOMETRIC_ITEM_KEYS.every((k) => scores[k] !== undefined)
    ? scores
    : undefined
}

// Rendered after the step inside its Suspense boundary: it only mounts once
// the step itself (consent checkbox included) is on screen, and unmounts
// whenever the boundary falls back to the spinner again.
function StepShown({ onShown }: { onShown: (shown: boolean) => void }) {
  useLayoutEffect(() => {
    onShown(true)
    return () => onShown(false)
  }, [onShown])
  return null
}

export default function RegisterPage() {
  const { user, signup } = useAuth()
  const { t } = useI18n()
  const router = useRouter()

  const [currentStep, setCurrentStep] = useState(1)
  const [formData, setFormData] = useState({
    // Step 1: Account
    username: '',
    email: '',
    name: '',
    password: '',
    confirmPassword: '',
    // Step 2: Legal Background
    legalExpertiseLevel: '',
    germanProficiency: '',
    degreeProgramType: '',
    currentSemester: '',
    // Step 3: Demographics
    gender: '',
    age: '',
    job: '',
    yearsOfExperience: '',
    // Step 4: Competence & Grades
    subjectiveCompetenceCivil: undefined as number | undefined,
    subjectiveCompetencePublic: undefined as number | undefined,
    subjectiveCompetenceCriminal: undefined as number | undefined,
    gradeZwischenpruefung: '',
    gradeVorgeruecktenubung: '',
    gradeFirstStaatsexamen: '',
    gradeSecondStaatsexamen: '',
    // Step 5: Psychometric Scales
    atiSScores: {} as Record<string, number>,
    pttAScores: {} as Record<string, number>,
    kiExperienceScores: {} as Record<string, number>,
    // Research data consent (gated by extended-edition slot)
    researchDataConsent: false,
  })
  const [error, setError] = useState<string | null>(null)
  const [isLoading, setIsLoading] = useState(false)
  // Step 1 asks the API whether the username or address is taken.
  const [checkingAccount, setCheckingAccount] = useState(false)
  const [invitationToken, setInvitationToken] = useState<string | null>(null)
  const [isInvitedUser, setIsInvitedUser] = useState(false)
  // Sign-up through an invite link (/register?invite_link=<token>): the new
  // account joins the link's organization or group once its address is
  // confirmed. ``inviteLink`` is what it joins (for the notice), and
  // ``inviteLinkReason`` why the link cannot be used any more.
  const [inviteLinkToken, setInviteLinkToken] = useState<string | null>(null)
  const [inviteLink, setInviteLink] = useState<InviteLinkPublic | null>(null)
  const [inviteLinkReason, setInviteLinkReason] =
    useState<InviteLinkUnavailableReason | null>(null)
  // Invitation signups don't open a session (the backend sets no cookie), so
  // the new member sees a short success screen and then signs in.
  const [invitedSignupDone, setInvitedSignupDone] = useState(false)
  const [redirectUrl, setRedirectUrl] = useState<string | null>(null)
  // Host-aware wordmark (Vertretbar on vertretbar.net); resolved after mount.
  const [brandName, setBrandName] = useState('BenGER')
  const [isVtr, setIsVtr] = useState(false)

  useEffect(() => {
    setBrandName(getHostBrandName())
    setIsVtr(isStudentLockedHost())
  }, [])
  const ResearchConsentSlot = useSlot(RESEARCH_CONSENT_SLOT)
  // The research-consent checkbox comes from an overlay that loads after
  // the page and is switched on per viewer: the form waits for both the
  // overlay load and that answer (and the checkbox's own code, see the
  // Suspense around the step), so the checkbox is there from its first
  // frame instead of appearing later, after a "next" that already reported
  // it missing.
  const extensionsSettled = useExtensionsSettled()
  const flagsReady = useFeatureFlagsReady()
  const formReady = extensionsSettled && flagsReady
  const [stepShown, setStepShown] = useState(false)

  // Options
  const degreeProgramTypes = [
    { value: 'staatsexamen', label: t('register.degreeProgram.staatsexamen') },
    { value: 'llb', label: t('register.degreeProgram.llb') },
    { value: 'llm', label: t('register.degreeProgram.llm') },
    { value: 'promotion', label: t('register.degreeProgram.promotion') },
    {
      value: 'not_applicable',
      label: t('register.degreeProgram.notApplicable'),
    },
  ]

  const genderOptions = [
    { value: 'maennlich', label: t('register.gender.male') },
    { value: 'weiblich', label: t('register.gender.female') },
    { value: 'divers', label: t('register.gender.diverse') },
    { value: 'keine_angabe', label: t('register.gender.preferNotToSay') },
  ]

  // Conditional field visibility, based on the expertise hierarchy. "Not
  // applicable" and no answer sit outside it and show no follow-up fields.
  const expertiseIdx = getExpertiseIndex(formData.legalExpertiseLevel)
  const showDegreeProgramField = expertiseIdx >= 1 // law_student and above
  const showSemesterField = formData.legalExpertiseLevel === 'law_student'
  const isIncomparableGradingProgram =
    formData.degreeProgramType === 'llb' || formData.degreeProgramType === 'llm'
  const showGradeZwischenpruefung =
    expertiseIdx >= 1 && !isIncomparableGradingProgram // law_student and above, not LLB/LLM
  const showGradeVorgeruecktenubung =
    expertiseIdx >= 1 && !isIncomparableGradingProgram // law_student and above, not LLB/LLM
  const showGradeFirstStaatsexamen =
    expertiseIdx >= 2 && !isIncomparableGradingProgram // referendar and above, not LLB/LLM
  const showGradeSecondStaatsexamen =
    expertiseIdx >= 3 && !isIncomparableGradingProgram // graduated_no_practice and above, not LLB/LLM

  // Step labels
  const stepLabels = [
    t('register.steps.account'),
    t('register.steps.legalBackground'),
    t('register.steps.demographics'),
    t('register.steps.competenceGrades'),
    t('register.steps.psychometricScales'),
  ]

  // Check for invitation token and redirect URL in URL params
  useEffect(() => {
    const params = new URLSearchParams(window.location.search)
    const token = params.get('invitation')
    const email = params.get('email')
    // Accept `next` as an alias for the legacy `redirect` param so the exam
    // share CTA can use a single param name across login + register (Issue #35).
    // Only internal paths survive; anything else falls back to the default
    // authed path (open-redirect guard).
    const redirect = authRedirect.sanitizeNext(
      params.get('redirect') || params.get('next'),
    )

    const linkToken = params.get('invite_link')
    if (linkToken && !token) {
      setInviteLinkToken(linkToken)
      inviteLinksAPI
        .lookup(linkToken)
        .then(setInviteLink)
        .catch((err) => setInviteLinkReason(inviteLinkUnavailableReason(err)))
    }

    if (token) {
      setInvitationToken(token)
      setIsInvitedUser(true)
      if (email) {
        setFormData((prev) => ({ ...prev, email }))
      }
    }

    if (redirect) {
      setRedirectUrl(redirect)
    }
  }, [])

  useEffect(() => {
    if (!invitedSignupDone) return
    const timer = setTimeout(
      () => router.push('/login'),
      INVITED_SUCCESS_REDIRECT_MS,
    )
    return () => clearTimeout(timer)
  }, [invitedSignupDone, router])

  // Redirect authenticated users to appropriate page
  useEffect(() => {
    if (user) {
      router.replace(redirectUrl || authRedirect.defaultAuthedPath())
    }
  }, [user, router, redirectUrl])

  // Prevent flash while redirecting
  if (user) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-white dark:bg-zinc-900">
        <div className="text-center">
          <div className="mx-auto mb-4 h-8 w-8 animate-spin rounded-full border-2 border-zinc-300 border-t-emerald-500 dark:border-zinc-600 dark:border-t-emerald-400"></div>
          <p className="text-zinc-600 dark:text-zinc-400">
            {t('register.redirecting')}
          </p>
        </div>
      </div>
    )
  }

  const handleChange = (
    e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>,
  ) => {
    setFormData((prev) => ({
      ...prev,
      [e.target.name]: e.target.value,
    }))
  }

  const handleGenderChange = (value: string) => {
    setFormData((prev) => ({ ...prev, gender: value }))
  }

  const handleLikertChange = (field: string, value: number) => {
    setFormData((prev) => ({ ...prev, [field]: value }))
  }

  const handleScoreChange = (
    scaleKey: 'atiSScores' | 'pttAScores' | 'kiExperienceScores',
    itemKey: string,
    value: number,
  ) => {
    setFormData((prev) => ({
      ...prev,
      [scaleKey]: {
        ...prev[scaleKey],
        [itemKey]: value,
      },
    }))
  }

  // Per-step validation
  const validateStep = (step: number): string | null => {
    switch (step) {
      case 1: {
        if (!formData.username.trim()) return t('register.usernameRequired')
        if (!formData.email.trim()) return t('register.emailRequired')
        if (!formData.name.trim()) return t('register.nameRequired')
        if (
          !formData.password ||
          formData.password.length < MIN_PASSWORD_LENGTH
        )
          return t('register.passwordTooShort')
        if (formData.password !== formData.confirmPassword)
          return t('register.passwordMismatch')
        // Research-data consent (extended edition only) is the one required
        // field that moved onto Step 1; it gates account creation.
        if (isResearchConsentMissing(formData.researchDataConsent))
          return t('register.researchConsent.required')
        return null
      }
      // Steps 2–5 collect optional research data — they never block.
      case 2:
      case 3:
      case 4:
      case 5:
        return null
      default:
        return null
    }
  }

  // A taken username or address is reported on the first page, not after
  // the four optional ones. When the check itself fails the form goes on:
  // the sign-up refuses a taken account anyway.
  const accountTakenError = async (): Promise<string | null> => {
    setCheckingAccount(true)
    try {
      const answer = await signupAPI.checkAvailability({
        username: formData.username.trim(),
        email: invitationToken ? undefined : formData.email.trim(),
      })
      if (answer?.email_taken) return EMAIL_TAKEN_DETAIL
      if (answer?.username_taken) return t('register.usernameTaken')
      return null
    } catch (err) {
      return rateLimitMessage(err, t)
    } finally {
      setCheckingAccount(false)
    }
  }

  const handleNext = async () => {
    const validationError = validateStep(currentStep)
    if (validationError) {
      setError(validationError)
      return
    }
    if (currentStep === 1) {
      const taken = await accountTakenError()
      if (taken) {
        setError(taken)
        return
      }
    }
    setError(null)
    setCurrentStep((prev) => Math.min(prev + 1, TOTAL_STEPS))
  }

  const handleBack = () => {
    setError(null)
    setCurrentStep((prev) => Math.max(prev - 1, 1))
  }

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault()

    // Only Step 1 (account info + consent) is required; steps 2–5 are
    // optional. Validate Step 1 explicitly so a stepper jump straight to the
    // final step can't bypass the account/consent requirements.
    const validationError = validateStep(1)
    if (validationError) {
      setError(validationError)
      return
    }

    setIsLoading(true)
    setError(null)

    try {
      await signup(
        formData.username,
        formData.email,
        formData.name,
        formData.password,
        {
          ...legalBackgroundPayload(formData),
          degree_program_type: formData.degreeProgramType || undefined,
          current_semester: formData.currentSemester
            ? parseInt(formData.currentSemester, 10)
            : undefined,
          gender: formData.gender || undefined,
          age: formData.age ? parseInt(formData.age, 10) : undefined,
          job: formData.job || undefined,
          years_of_experience: formData.yearsOfExperience
            ? parseInt(formData.yearsOfExperience, 10)
            : undefined,
          subjective_competence_civil: formData.subjectiveCompetenceCivil,
          subjective_competence_public: formData.subjectiveCompetencePublic,
          subjective_competence_criminal: formData.subjectiveCompetenceCriminal,
          grade_zwischenpruefung: formData.gradeZwischenpruefung
            ? parseFloat(formData.gradeZwischenpruefung.replace(',', '.'))
            : undefined,
          grade_vorgeruecktenubung: formData.gradeVorgeruecktenubung
            ? parseFloat(formData.gradeVorgeruecktenubung.replace(',', '.'))
            : undefined,
          grade_first_staatsexamen: formData.gradeFirstStaatsexamen
            ? parseFloat(formData.gradeFirstStaatsexamen.replace(',', '.'))
            : undefined,
          grade_second_staatsexamen: formData.gradeSecondStaatsexamen
            ? parseFloat(formData.gradeSecondStaatsexamen.replace(',', '.'))
            : undefined,
          ati_s_scores: completeScaleOrUndefined(formData.atiSScores),
          ptt_a_scores: completeScaleOrUndefined(formData.pttAScores),
          ki_experience_scores: completeScaleOrUndefined(
            formData.kiExperienceScores,
          ),
          ...researchConsentPayload(formData.researchDataConsent),
          ...(inviteLinkToken && !invitationToken
            ? { invite_link_token: inviteLinkToken }
            : {}),
        },
        invitationToken || undefined,
        redirectUrl ?? undefined,
      )
      if (invitationToken) setInvitedSignupDone(true)
    } catch (err) {
      const linkReason = inviteLinkUnavailableReason(err)
      setError(
        linkReason
          ? t(`joinLink.unavailable.${linkReason}.text`)
          : err instanceof Error && err.message === USERNAME_TAKEN_DETAIL
            ? t('register.usernameTaken')
            : err instanceof Error
              ? err.message
              : t('register.registrationFailed'),
      )
    } finally {
      setIsLoading(false)
    }
  }

  const labelClassName =
    'block text-sm font-medium text-zinc-900 dark:text-white'

  const formLoading = (
    <div
      className="flex justify-center py-12"
      data-testid="register-form-loading"
    >
      <div className="h-8 w-8 animate-spin rounded-full border-2 border-zinc-300 border-t-emerald-500 dark:border-zinc-600 dark:border-t-emerald-400"></div>
    </div>
  )

  // Step rendering functions

  // Shown atop steps 2–5: these pages collect optional research data.
  const OptionalNotice = () => (
    <div data-testid="register-optional-notice">
      <Alert variant="info">
        <p className="text-sm text-zinc-700 dark:text-zinc-300">
          {t('register.optionalPageNotice')}
        </p>
      </Alert>
    </div>
  )

  const renderStep1 = () => (
    <div className="space-y-4" data-testid="register-step-1">
      <div>
        <label htmlFor="name" className={labelClassName}>
          {t('register.name')} *
        </label>
        <div className="mt-1">
          <Input
            id="name"
            name="name"
            type="text"
            autoComplete="name"
            required
            value={formData.name}
            onChange={handleChange}
            placeholder={t('register.namePlaceholder')}
            data-testid="auth-register-name-input"
          />
        </div>
      </div>

      <div>
        <label htmlFor="username" className={labelClassName}>
          {t('register.username')} *
        </label>
        <div className="mt-1">
          <Input
            id="username"
            name="username"
            type="text"
            autoComplete="username"
            required
            value={formData.username}
            onChange={handleChange}
            placeholder={t('register.usernamePlaceholder')}
            data-testid="auth-register-username-input"
          />
        </div>
      </div>

      <div>
        <label htmlFor="email" className={labelClassName}>
          {t('register.email')} *
        </label>
        <div className="mt-1">
          <Input
            id="email"
            name="email"
            type="email"
            autoComplete="email"
            required
            value={formData.email}
            onChange={handleChange}
            disabled={isInvitedUser}
            placeholder={t('register.emailPlaceholder')}
            data-testid="auth-register-email-input"
          />
        </div>
      </div>

      <div>
        <label htmlFor="password" className={labelClassName}>
          {t('register.password')} *
        </label>
        <div className="mt-1">
          <Input
            id="password"
            name="password"
            type="password"
            autoComplete="new-password"
            required
            value={formData.password}
            onChange={handleChange}
            placeholder={t('register.passwordPlaceholder')}
            data-testid="auth-register-password-input"
          />
        </div>
      </div>

      <div>
        <label htmlFor="confirmPassword" className={labelClassName}>
          {t('register.confirmPassword')} *
        </label>
        <div className="mt-1">
          <Input
            id="confirmPassword"
            name="confirmPassword"
            type="password"
            autoComplete="new-password"
            required
            value={formData.confirmPassword}
            onChange={handleChange}
            placeholder={t('register.confirmPasswordPlaceholder')}
            data-testid="auth-register-confirm-password-input"
          />
        </div>
      </div>

      {/*
        Research-data consent (extended edition only). The slot key is named
        `signup-step5-consent` for historical reasons — it now renders here at
        the bottom of Step 1 and is required to create an account.
      */}
      {ResearchConsentSlot && (
        <div className="border-t border-zinc-200 pt-4 dark:border-zinc-700">
          <ResearchConsentSlot
            value={formData.researchDataConsent}
            onChange={(v: boolean) =>
              setFormData((prev) => ({ ...prev, researchDataConsent: v }))
            }
          />
        </div>
      )}
    </div>
  )

  const renderStep2 = () => (
    <div className="space-y-4" data-testid="register-step-2">
      <OptionalNotice />
      <div>
        <h3 className="text-lg font-semibold text-zinc-900 dark:text-white">
          {t('register.legalExpertiseTitle')}
        </h3>
        <p className="mt-1 text-sm text-zinc-600 dark:text-zinc-400">
          {t('register.legalExpertiseDescription')}
        </p>
      </div>

      <LegalBackgroundFields
        legalExpertiseLevel={formData.legalExpertiseLevel}
        germanProficiency={formData.germanProficiency}
        onLegalExpertiseLevelChange={(v) =>
          setFormData((prev) => ({ ...prev, legalExpertiseLevel: v }))
        }
        onGermanProficiencyChange={(v) =>
          setFormData((prev) => ({ ...prev, germanProficiency: v }))
        }
        labelClassName={labelClassName}
        testIdPrefix="auth-register"
      />

      {showDegreeProgramField && (
        <div>
          <label htmlFor="degreeProgramType" className={labelClassName}>
            {t('register.degreeProgramType')}
          </label>
          <div
            className="mt-1"
            data-testid="auth-register-degree-program-select"
          >
            <Select
              value={formData.degreeProgramType}
              onValueChange={(v) =>
                setFormData((prev) => ({ ...prev, degreeProgramType: v }))
              }
              displayValue={
                degreeProgramTypes.find(
                  (dt) => dt.value === formData.degreeProgramType,
                )?.label
              }
            >
              <SelectTrigger>
                <SelectValue placeholder={t('register.selectOption')} />
              </SelectTrigger>
              <SelectContent>
                {degreeProgramTypes.map((type) => (
                  <SelectItem key={type.value} value={type.value}>
                    {type.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
        </div>
      )}

      {showSemesterField && (
        <div>
          <label htmlFor="currentSemester" className={labelClassName}>
            {t('register.currentSemester')}
          </label>
          <div className="mt-1">
            <Input
              type="number"
              id="currentSemester"
              name="currentSemester"
              min="1"
              max="20"
              value={formData.currentSemester}
              onChange={handleChange}
              placeholder={t('register.currentSemesterPlaceholder')}
              data-testid="auth-register-semester-input"
            />
          </div>
        </div>
      )}
    </div>
  )

  const renderStep3 = () => (
    <div className="space-y-4" data-testid="register-step-3">
      <OptionalNotice />
      <div>
        <h3 className="text-lg font-semibold text-zinc-900 dark:text-white">
          {t('register.steps.demographics')}
        </h3>
        <p className="mt-1 text-sm text-zinc-600 dark:text-zinc-400">
          {t('register.demographicsDescription')}
        </p>
      </div>

      <div>
        <label className={labelClassName}>{t('register.gender.label')}</label>
        <div className="mt-2 space-y-2" data-testid="register-gender-options">
          {genderOptions.map((option) => (
            <label
              key={option.value}
              className="flex cursor-pointer items-center space-x-3"
            >
              <input
                type="radio"
                name="gender"
                value={option.value}
                checked={formData.gender === option.value}
                onChange={() => handleGenderChange(option.value)}
                className="h-4 w-4 border-zinc-300 text-emerald-600 focus:ring-emerald-500 dark:border-zinc-600 dark:bg-zinc-800"
                data-testid={`register-gender-${option.value}`}
              />
              <span className="text-sm text-zinc-700 dark:text-zinc-300">
                {option.label}
              </span>
            </label>
          ))}
        </div>
      </div>

      <div>
        <label htmlFor="age" className={labelClassName}>
          {t('register.ageLabel')}
        </label>
        <div className="mt-1">
          <Input
            type="number"
            id="age"
            name="age"
            min="1"
            max="150"
            value={formData.age}
            onChange={handleChange}
            placeholder={t('register.agePlaceholder')}
            data-testid="register-age-input"
          />
        </div>
      </div>

      <div>
        <label htmlFor="job" className={labelClassName}>
          {t('register.jobLabel')}
        </label>
        <div className="mt-1">
          <Input
            type="text"
            id="job"
            name="job"
            value={formData.job}
            onChange={handleChange}
            placeholder={t('register.jobPlaceholder')}
            data-testid="register-job-input"
          />
        </div>
      </div>

      <div>
        <label htmlFor="yearsOfExperience" className={labelClassName}>
          {t('register.yearsOfExperienceLabel')}
        </label>
        <div className="mt-1">
          <Input
            type="number"
            id="yearsOfExperience"
            name="yearsOfExperience"
            min="0"
            max="100"
            value={formData.yearsOfExperience}
            onChange={handleChange}
            placeholder={t('register.yearsOfExperiencePlaceholder')}
            data-testid="register-years-of-experience-input"
          />
        </div>
      </div>
    </div>
  )

  const renderStep4 = () => (
    <div className="space-y-6" data-testid="register-step-4">
      <OptionalNotice />
      <div>
        <h3 className="text-lg font-semibold text-zinc-900 dark:text-white">
          {t('register.steps.competenceGrades')}
        </h3>
        <p className="mt-1 text-sm text-zinc-600 dark:text-zinc-400">
          {t('register.competence.description')}
        </p>
      </div>

      <div className="space-y-4">
        <LikertScale
          name="subjectiveCompetenceCivil"
          label={t('register.competence.civil')}
          value={formData.subjectiveCompetenceCivil}
          onChange={(val) =>
            handleLikertChange('subjectiveCompetenceCivil', val)
          }
        />
        <LikertScale
          name="subjectiveCompetencePublic"
          label={t('register.competence.public')}
          value={formData.subjectiveCompetencePublic}
          onChange={(val) =>
            handleLikertChange('subjectiveCompetencePublic', val)
          }
        />
        <LikertScale
          name="subjectiveCompetenceCriminal"
          label={t('register.competence.criminal')}
          value={formData.subjectiveCompetenceCriminal}
          onChange={(val) =>
            handleLikertChange('subjectiveCompetenceCriminal', val)
          }
        />
      </div>

      {(showGradeZwischenpruefung ||
        showGradeVorgeruecktenubung ||
        showGradeFirstStaatsexamen ||
        showGradeSecondStaatsexamen) && (
        <div className="space-y-4 border-t border-zinc-200 pt-4 dark:border-zinc-700">
          <h4 className="text-sm font-medium text-zinc-900 dark:text-white">
            {t('register.grades.title')}
          </h4>
          <p className="text-xs text-zinc-500 dark:text-zinc-400">
            {t('register.grades.description')}
          </p>

          {showGradeZwischenpruefung && (
            <div>
              <label htmlFor="gradeZwischenpruefung" className={labelClassName}>
                {t('register.grades.zwischenpruefung')}
              </label>
              <div className="mt-1">
                <Input
                  type="text"
                  inputMode="decimal"
                  id="gradeZwischenpruefung"
                  name="gradeZwischenpruefung"
                  value={formData.gradeZwischenpruefung}
                  onChange={handleChange}
                  placeholder="0,00 - 18,00"
                  data-testid="register-grade-zwischenpruefung"
                />
              </div>
            </div>
          )}

          {showGradeVorgeruecktenubung && (
            <div>
              <label
                htmlFor="gradeVorgeruecktenubung"
                className={labelClassName}
              >
                {t('register.grades.vorgeruecktenubung')}
              </label>
              <div className="mt-1">
                <Input
                  type="text"
                  inputMode="decimal"
                  id="gradeVorgeruecktenubung"
                  name="gradeVorgeruecktenubung"
                  value={formData.gradeVorgeruecktenubung}
                  onChange={handleChange}
                  placeholder="0,00 - 18,00"
                  data-testid="register-grade-vorgeruecktenubung"
                />
              </div>
            </div>
          )}

          {showGradeFirstStaatsexamen && (
            <div>
              <label
                htmlFor="gradeFirstStaatsexamen"
                className={labelClassName}
              >
                {t('register.grades.firstStaatsexamen')}
              </label>
              <div className="mt-1">
                <Input
                  type="text"
                  inputMode="decimal"
                  id="gradeFirstStaatsexamen"
                  name="gradeFirstStaatsexamen"
                  value={formData.gradeFirstStaatsexamen}
                  onChange={handleChange}
                  placeholder="0,00 - 18,00"
                  data-testid="register-grade-first-staatsexamen"
                />
              </div>
            </div>
          )}

          {showGradeSecondStaatsexamen && (
            <div>
              <label
                htmlFor="gradeSecondStaatsexamen"
                className={labelClassName}
              >
                {t('register.grades.secondStaatsexamen')}
              </label>
              <div className="mt-1">
                <Input
                  type="text"
                  inputMode="decimal"
                  id="gradeSecondStaatsexamen"
                  name="gradeSecondStaatsexamen"
                  value={formData.gradeSecondStaatsexamen}
                  onChange={handleChange}
                  placeholder="0,00 - 18,00"
                  data-testid="register-grade-second-staatsexamen"
                />
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  )

  const renderStep5 = () => (
    <div className="space-y-6" data-testid="register-step-5">
      <OptionalNotice />
      <div>
        <h3 className="text-lg font-semibold text-zinc-900 dark:text-white">
          {t('register.steps.psychometricScales')}
        </h3>
        <p className="mt-1 text-sm text-zinc-600 dark:text-zinc-400">
          {t('register.psychometricDescription')}
        </p>
      </div>

      {/* ATI-S Scale */}
      <div className="space-y-3">
        <h4 className="text-sm font-semibold text-zinc-900 dark:text-white">
          {t('register.atiS.title')}
        </h4>
        <LikertScale
          name="atiS_item1"
          label={t('register.atiS.item1')}
          value={formData.atiSScores.item_1}
          onChange={(val) => handleScoreChange('atiSScores', 'item_1', val)}
        />
        <LikertScale
          name="atiS_item2"
          label={t('register.atiS.item2')}
          value={formData.atiSScores.item_2}
          onChange={(val) => handleScoreChange('atiSScores', 'item_2', val)}
        />
        <LikertScale
          name="atiS_item3"
          label={t('register.atiS.item3')}
          value={formData.atiSScores.item_3}
          onChange={(val) => handleScoreChange('atiSScores', 'item_3', val)}
        />
        <LikertScale
          name="atiS_item4"
          label={t('register.atiS.item4')}
          value={formData.atiSScores.item_4}
          onChange={(val) => handleScoreChange('atiSScores', 'item_4', val)}
        />
      </div>

      {/* PTT-A Scale */}
      <div className="space-y-3 border-t border-zinc-200 pt-4 dark:border-zinc-700">
        <h4 className="text-sm font-semibold text-zinc-900 dark:text-white">
          {t('register.pttA.title')}
        </h4>
        <LikertScale
          name="pttA_item1"
          label={t('register.pttA.item1')}
          value={formData.pttAScores.item_1}
          onChange={(val) => handleScoreChange('pttAScores', 'item_1', val)}
        />
        <LikertScale
          name="pttA_item2"
          label={t('register.pttA.item2')}
          value={formData.pttAScores.item_2}
          onChange={(val) => handleScoreChange('pttAScores', 'item_2', val)}
        />
        <LikertScale
          name="pttA_item3"
          label={t('register.pttA.item3')}
          value={formData.pttAScores.item_3}
          onChange={(val) => handleScoreChange('pttAScores', 'item_3', val)}
        />
        <LikertScale
          name="pttA_item4"
          label={t('register.pttA.item4')}
          value={formData.pttAScores.item_4}
          onChange={(val) => handleScoreChange('pttAScores', 'item_4', val)}
        />
      </div>

      {/* KI-Erfahrung Scale */}
      <div className="space-y-3 border-t border-zinc-200 pt-4 dark:border-zinc-700">
        <h4 className="text-sm font-semibold text-zinc-900 dark:text-white">
          {t('register.kiExperience.title')}
        </h4>
        <LikertScale
          name="kiExperience_item1"
          label={t('register.kiExperience.item1')}
          value={formData.kiExperienceScores.item_1}
          onChange={(val) =>
            handleScoreChange('kiExperienceScores', 'item_1', val)
          }
        />
        <LikertScale
          name="kiExperience_item2"
          label={t('register.kiExperience.item2')}
          value={formData.kiExperienceScores.item_2}
          onChange={(val) =>
            handleScoreChange('kiExperienceScores', 'item_2', val)
          }
        />
        <LikertScale
          name="kiExperience_item3"
          label={t('register.kiExperience.item3')}
          value={formData.kiExperienceScores.item_3}
          onChange={(val) =>
            handleScoreChange('kiExperienceScores', 'item_3', val)
          }
        />
        <LikertScale
          name="kiExperience_item4"
          label={t('register.kiExperience.item4')}
          value={formData.kiExperienceScores.item_4}
          onChange={(val) =>
            handleScoreChange('kiExperienceScores', 'item_4', val)
          }
        />
      </div>
    </div>
  )

  const renderCurrentStep = () => {
    switch (currentStep) {
      case 1:
        return renderStep1()
      case 2:
        return renderStep2()
      case 3:
        return renderStep3()
      case 4:
        return renderStep4()
      case 5:
        return renderStep5()
      default:
        return null
    }
  }

  if (invitedSignupDone) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-white px-6 dark:bg-zinc-900">
        <div
          className="w-full max-w-md text-center"
          data-testid="register-invited-success"
        >
          <CheckCircleIcon className="mx-auto mb-4 h-12 w-12 text-emerald-500" />
          <h1 className="mb-2 text-2xl font-bold text-zinc-900 dark:text-white">
            {t('register.invitedSuccess.title')}
          </h1>
          <p className="mb-6 text-zinc-600 dark:text-zinc-400">
            {t('register.invitedSuccess.description')}
          </p>
          <p className="text-sm text-zinc-500 dark:text-zinc-400">
            {t('register.invitedSuccess.redirecting')}{' '}
            <Link
              href="/login"
              className="font-medium text-emerald-600 hover:text-emerald-500 dark:text-emerald-400 dark:hover:text-emerald-300"
            >
              {t('register.invitedSuccess.loginNow')}
            </Link>
          </p>
        </div>
      </div>
    )
  }

  return (
    <div className="min-h-screen bg-white dark:bg-zinc-900">
      {/* Minimal Header */}
      <header className="relative z-10">
        <nav
          className="mx-auto flex max-w-7xl items-center justify-between p-6 lg:px-8"
          aria-label={t('layout.minimal.globalNav')}
        >
          <div className="flex lg:flex-1">
            <Link href="/" className="-m-1.5 p-1.5">
              <span className="sr-only">{brandName}</span>
              <div className="flex items-center gap-2 text-xl font-bold text-zinc-900 dark:text-white">
                {isVtr ? (
                  <VertretbarMarkIcon className="h-7 w-7 text-emerald-500" />
                ) : (
                  <span className="text-2xl">🤘</span>
                )}
                <span>{brandName}</span>
              </div>
            </Link>
          </div>

          <div className="flex items-center gap-4">
            <Link
              href="/"
              className="hidden text-sm whitespace-nowrap text-zinc-600 hover:text-zinc-900 sm:inline dark:text-zinc-400 dark:hover:text-white"
            >
              {t('register.backToLanding')}
            </Link>
            <div className="ml-4 flex items-center gap-2">
              <LanguageSwitcher />
              <ThemeToggle />
            </div>
          </div>
        </nav>
      </header>

      {/* Main Content */}
      <main className="flex min-h-[calc(100vh-80px)] items-center justify-center px-6 py-12 lg:px-8">
        <div className="w-full max-w-lg space-y-8">
          {/* Header */}
          <div className="text-center">
            <h1 className="text-3xl font-bold tracking-tight text-zinc-900 dark:text-white">
              {t('register.title')}
            </h1>
            <p className="mt-2 text-sm text-zinc-600 dark:text-zinc-400">
              <Link
                href={
                  // From an invite link or a project share, signing in
                  // returns to it.
                  inviteLinkToken
                    ? `/login?next=${encodeURIComponent(`/join/${inviteLinkToken}`)}`
                    : authRedirect.loginHref(redirectUrl)
                }
                className="font-medium text-emerald-600 hover:text-emerald-500 dark:text-emerald-400 dark:hover:text-emerald-300"
                data-testid="auth-register-login-link"
              >
                {t('register.login')}
              </Link>
            </p>
          </div>

          {/* Invite link notice: what the new account joins */}
          {inviteLinkToken && !isInvitedUser && (
            <div data-testid="register-invite-link-notice">
              {inviteLinkReason ? (
                <Alert variant="warning">
                  <p className="text-sm text-zinc-700 dark:text-zinc-300">
                    {t(`joinLink.unavailable.${inviteLinkReason}.text`)}
                  </p>
                </Alert>
              ) : (
                <Alert variant="info">
                  <p className="text-sm text-zinc-700 dark:text-zinc-300">
                    {inviteLink
                      ? t('register.inviteLinkNotice', {
                          target: inviteLink.group_name
                            ? t('joinLink.targetGroup', {
                                group: inviteLink.group_name,
                                organization: inviteLink.organization_name,
                              })
                            : inviteLink.organization_name,
                        })
                      : t('register.inviteLinkNoticeGeneric')}
                  </p>
                </Alert>
              )}
            </div>
          )}

          {/* Invitation Notice */}
          {isInvitedUser && (
            <div className="rounded-md bg-emerald-50 p-4 dark:bg-emerald-900/20">
              <div className="text-sm text-emerald-700 dark:text-emerald-400">
                {t('register.invitationNotice')}
              </div>
            </div>
          )}

          {/* Step Indicator */}
          <div data-testid="register-stepper">
            <div className="flex items-center justify-between">
              {Array.from({ length: TOTAL_STEPS }, (_, i) => i + 1).map(
                (step) => {
                  const isCompleted = step < currentStep
                  const isActive = step === currentStep
                  return (
                    <button
                      key={step}
                      type="button"
                      onClick={() => {
                        setError(null)
                        setCurrentStep(step)
                      }}
                      className="flex cursor-pointer flex-col items-center"
                    >
                      <div
                        className={`flex h-8 w-8 items-center justify-center rounded-full border-2 text-xs font-semibold transition-colors ${
                          isCompleted
                            ? 'border-emerald-600 bg-emerald-600 text-white dark:border-emerald-500 dark:bg-emerald-500'
                            : isActive
                              ? 'border-emerald-600 bg-white text-emerald-600 dark:border-emerald-400 dark:bg-zinc-900 dark:text-emerald-400'
                              : 'border-zinc-300 bg-white text-zinc-400 dark:border-zinc-600 dark:bg-zinc-900 dark:text-zinc-500'
                        }`}
                        data-testid={`register-step-indicator-${step}`}
                      >
                        {isCompleted ? (
                          <svg
                            className="h-4 w-4"
                            fill="none"
                            viewBox="0 0 24 24"
                            strokeWidth={2.5}
                            stroke="currentColor"
                          >
                            <path
                              strokeLinecap="round"
                              strokeLinejoin="round"
                              d="M4.5 12.75l6 6 9-13.5"
                            />
                          </svg>
                        ) : (
                          step
                        )}
                      </div>
                      <span
                        className={`mt-1 hidden text-[10px] leading-tight sm:block ${
                          isActive
                            ? 'font-medium text-emerald-600 dark:text-emerald-400'
                            : 'text-zinc-400 dark:text-zinc-500'
                        }`}
                      >
                        {stepLabels[step - 1]}
                      </span>
                    </button>
                  )
                },
              )}
            </div>
            {/* Mobile step label */}
            <p className="mt-2 text-center text-xs text-zinc-500 sm:hidden dark:text-zinc-400">
              {t('register.stepOf', {
                current: String(currentStep),
                total: String(TOTAL_STEPS),
              })}{' '}
              - {stepLabels[currentStep - 1]}
            </p>
          </div>

          {/* Registration Form */}
          <form
            onSubmit={handleSubmit}
            className="space-y-6"
            data-testid="auth-register-form"
          >
            {error && (
              <div
                className="rounded-md bg-red-50 p-4 dark:bg-red-900/20"
                data-testid="auth-register-error-message"
              >
                {error === EMAIL_TAKEN_DETAIL && inviteLinkToken ? (
                  // Someone with an account opened an invite link: they
                  // sign in and join with that account, never a second one.
                  <div
                    className="space-y-2 text-sm text-red-700 dark:text-red-400"
                    data-testid="register-invite-link-email-taken"
                  >
                    <p>{t('register.inviteLinkEmailTaken')}</p>
                    <p>
                      <Link
                        href={`/login?next=${encodeURIComponent(`/join/${inviteLinkToken}`)}`}
                        className="font-medium underline hover:text-red-600 dark:hover:text-red-300"
                        data-testid="register-invite-link-login"
                      >
                        {t('register.inviteLinkLogin')}
                      </Link>
                    </p>
                  </div>
                ) : error === EMAIL_TAKEN_DETAIL ? (
                  <div className="space-y-2 text-sm text-red-700 dark:text-red-400">
                    <p>{t('register.emailTaken')}</p>
                    <p>
                      <Link
                        href={`/reset-password?email=${encodeURIComponent(formData.email.trim())}`}
                        className="font-medium underline hover:text-red-600 dark:hover:text-red-300"
                        data-testid="register-email-taken-reset-link"
                      >
                        {t('register.emailTakenResetPassword')}
                      </Link>
                      {' · '}
                      <Link
                        href={authRedirect.loginHref(redirectUrl)}
                        className="font-medium underline hover:text-red-600 dark:hover:text-red-300"
                        data-testid="register-email-taken-login-link"
                      >
                        {t('register.login')}
                      </Link>
                    </p>
                  </div>
                ) : (
                  <div className="text-sm text-red-700 dark:text-red-400">
                    {error}
                  </div>
                )}
              </div>
            )}

            {formReady ? (
              // The consent checkbox is loaded on demand: the step waits
              // for it rather than showing it a moment after the fields.
              <Suspense fallback={formLoading}>
                {renderCurrentStep()}
                <StepShown onShown={setStepShown} />
              </Suspense>
            ) : (
              formLoading
            )}

            {/* Navigation Buttons */}
            <div className="flex items-center justify-between gap-3 pt-2">
              {currentStep > 1 ? (
                <Button
                  type="button"
                  variant="outline"
                  onClick={handleBack}
                  data-testid="register-back-button"
                >
                  {t('register.stepBack')}
                </Button>
              ) : (
                <div />
              )}

              {currentStep < TOTAL_STEPS ? (
                // Distinct keys: without them React reuses the DOM button and
                // flips its type to "submit" while the step-4 click is still
                // being dispatched, so the browser submits the form at once.
                <Button
                  variant="filled"
                  key="next"
                  type="button"
                  onClick={() => void handleNext()}
                  disabled={checkingAccount || !stepShown}

                  data-testid="register-next-button"
                >
                  {t('register.stepNext')}
                </Button>
              ) : (
                <Button
                  variant="filled"
                  key="submit"
                  type="submit"
                  disabled={isLoading}

                  data-testid="auth-register-submit-button"
                >
                  {isLoading ? (
                    <div className="flex items-center justify-center">
                      <div className="mr-2 h-4 w-4 animate-spin rounded-full border-2 border-white/30 border-t-white"></div>
                      {t('register.loading')}
                    </div>
                  ) : (
                    t('register.button')
                  )}
                </Button>
              )}
            </div>
          </form>

          {/* Privacy Notice */}
          <div className="text-center text-xs text-zinc-500 dark:text-zinc-400">
            {t('register.terms')}{' '}
            <Link
              href="/about/data-protection"
              className="underline hover:text-zinc-700 dark:hover:text-zinc-300"
            >
              {t('register.privacyLink')}
            </Link>
            {t('register.to')}
          </div>
        </div>
      </main>
    </div>
  )
}

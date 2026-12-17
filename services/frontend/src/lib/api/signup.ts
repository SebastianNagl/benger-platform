/**
 * Checks the registration form makes before the account is created
 * (`POST /auth/signup/check`): whether a username or an email address
 * already has an account, so the first page of the form can say so.
 */

import apiClient from '@/lib/api'

export interface SignupAvailability {
  username_taken: boolean
  email_taken: boolean
}

export const signupAPI = {
  checkAvailability: async (body: {
    username?: string
    email?: string
  }): Promise<SignupAvailability> => apiClient.post('/auth/signup/check', body),
}

export default signupAPI

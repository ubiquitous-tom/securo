import { describe, expect, it, vi } from 'vitest'
import { screen, waitFor } from '@testing-library/react'

import RecurringPage from '@/pages/recurring'
import { renderWithProviders, t } from '@/test/utils'

const api = vi.hoisted(() => ({
  recurring: { list: vi.fn(), create: vi.fn(), update: vi.fn(), delete: vi.fn(), generate: vi.fn() },
  categories: { list: vi.fn(async () => []), listIncludingHidden: vi.fn(async () => []) },
  categoryGroups: { list: vi.fn(async () => []) },
  accounts: { list: vi.fn(async () => []) },
  currencies: { list: vi.fn(async () => []) },
  subscriptions: { candidates: vi.fn(async () => []), detect: vi.fn() },
}))

vi.mock('@/lib/api', () => ({
  recurring: api.recurring,
  categories: api.categories,
  categoryGroups: api.categoryGroups,
  accounts: api.accounts,
  currencies: api.currencies,
  subscriptions: api.subscriptions,
}))

vi.mock('@/hooks/use-display-locale', () => ({
  useDisplayLocale: () => 'en-US',
  useDateLocale: () => 'en-US',
}))

vi.mock('@/contexts/auth-context', () => ({
  useAuth: () => ({ user: { preferences: { currency_display: 'USD' } } }),
}))

vi.mock('@/contexts/workspace-context', () => ({
  useWorkspace: () => ({ canWrite: true }),
}))

vi.mock('@/hooks/use-privacy-mode', () => ({
  usePrivacyMode: () => ({ mask: (value: string) => value }),
}))

const bills = [
  {
    id: 'r1', description: 'Interest', amount: 12, currency: 'USD', type: 'debit',
    frequency: 'monthly', next_occurrence: '2026-10-01', is_active: true, category_id: null,
    account_id: null, detected: true,
  },
  {
    id: 'r2', description: 'Netflix', amount: 15, currency: 'USD', type: 'debit',
    frequency: 'monthly', next_occurrence: '2026-10-05', is_active: true, category_id: null,
    account_id: null, detected: true,
  },
]

describe('RecurringPage bulk categorization', () => {
  it('assigns one category to every checked bill in a single pass', async () => {
    api.recurring.list.mockResolvedValue(bills)
    api.categories.list.mockResolvedValue([{ id: 'cat1', name: 'Software & Services', group_id: null }] as never)
    api.recurring.update.mockResolvedValue({})
    const { user } = renderWithProviders(<RecurringPage />)

    await screen.findByText('Interest')
    await user.click(screen.getByRole('checkbox', { name: t('recurring.selectRow', { description: 'Interest' }) }))
    await user.click(screen.getByRole('checkbox', { name: t('recurring.selectRow', { description: 'Netflix' }) }))

    expect(screen.getByText(t('recurring.selectedCount', { count: 2 }))).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: /no category/i }))
    await user.click(await screen.findByText('Software & Services'))
    await user.click(screen.getByRole('button', { name: t('recurring.applyToSelected') }))

    await waitFor(() => expect(api.recurring.update).toHaveBeenCalledTimes(2))
    expect(api.recurring.update).toHaveBeenCalledWith('r1', { category_id: 'cat1' })
    expect(api.recurring.update).toHaveBeenCalledWith('r2', { category_id: 'cat1' })
  })
})

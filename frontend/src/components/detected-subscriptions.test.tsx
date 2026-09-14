import { describe, expect, it, vi, beforeEach } from 'vitest'
import { screen, waitFor } from '@testing-library/react'

import { renderWithProviders, t } from '@/test/utils'
import { DetectedSubscriptions } from './detected-subscriptions'
import { accounts, categories, subscriptions } from '@/lib/api'

vi.mock('@/lib/api', () => ({
  accounts: { list: vi.fn(async () => []) },
  categories: { list: vi.fn(async () => []) },
  categoryGroups: { list: vi.fn(async () => []) },
  subscriptions: {
    candidates: vi.fn(),
    detect: vi.fn(),
    confirm: vi.fn(),
    decline: vi.fn(),
  },
}))

vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

const candidate = {
  id: 'c1',
  merchant_key: 'netflix',
  display_name: 'NETFLIX.COM',
  currency: 'BRL',
  account_id: null,
  cadence: 'monthly' as const,
  median_interval_days: 30,
  latest_amount: 39.9,
  first_seen: '2026-01-05',
  last_seen: '2026-06-05',
  occurrence_count: 6,
  scores: { cadence_consistency: 1, occurrence_count: 6, amount_stability: 0.98 },
  status: 'pending' as const,
  created_at: '2026-06-06T00:00:00Z',
  descriptor: null,
}

describe('DetectedSubscriptions', () => {
  beforeEach(() => vi.clearAllMocks())

  it('renders nothing when there is nothing to decide', async () => {
    vi.mocked(subscriptions.candidates).mockResolvedValue([])
    const { container } = renderWithProviders(<DetectedSubscriptions />)
    await waitFor(() => expect(subscriptions.candidates).toHaveBeenCalled())
    expect(container.querySelector('[data-testid="detected-subscriptions"]')).toBeNull()
  })

  it('shows a candidate with its evidence and three answers', async () => {
    vi.mocked(subscriptions.candidates).mockResolvedValue([candidate])
    renderWithProviders(<DetectedSubscriptions />)

    expect(await screen.findByText('NETFLIX.COM')).toBeInTheDocument()
    expect(screen.getByText(/6 charges since/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: t('recurring.subscriptions.trackAsBill') })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: t('recurring.subscriptions.watchOnly') })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: t('recurring.subscriptions.notRecurring') })).toBeInTheDocument()
  })

  it('names the account a charge hits, because "Interest" alone says nothing', async () => {
    vi.mocked(subscriptions.candidates).mockResolvedValue([
      { ...candidate, display_name: 'Interest', account_id: 'a1' },
    ])
    vi.mocked(accounts.list).mockResolvedValue([
      { id: 'a1', name: 'Apple Card', display_name: null },
    ] as never)
    renderWithProviders(<DetectedSubscriptions />)

    expect(await screen.findByText(/Apple Card/)).toBeInTheDocument()
  })

  it("keeps the bank's own words when the payee name hides them", async () => {
    vi.mocked(subscriptions.candidates).mockResolvedValue([
      {
        ...candidate,
        display_name: 'Fidelity',
        descriptor: 'REINVESTMENT FIDELITY GOVERNMENT CASH RESERVES (FDRXX)',
      },
    ])
    renderWithProviders(<DetectedSubscriptions />)

    expect(await screen.findByText('Fidelity')).toBeInTheDocument()
    expect(screen.getByText(/FDRXX/)).toBeInTheDocument()
  })

  it('confirms as a bill with no category picked', async () => {
    vi.mocked(subscriptions.candidates).mockResolvedValue([candidate])
    vi.mocked(subscriptions.confirm).mockResolvedValue({} as never)
    const { user } = renderWithProviders(<DetectedSubscriptions />)

    await user.click(await screen.findByRole('button', { name: t('recurring.subscriptions.trackAsBill') }))

    expect(subscriptions.confirm).toHaveBeenCalledWith('c1', { mode: 'bill', category_id: null })
  })

  it('confirms as watch-only', async () => {
    vi.mocked(subscriptions.candidates).mockResolvedValue([candidate])
    vi.mocked(subscriptions.confirm).mockResolvedValue({} as never)
    const { user } = renderWithProviders(<DetectedSubscriptions />)

    await user.click(await screen.findByRole('button', { name: t('recurring.subscriptions.watchOnly') }))

    expect(subscriptions.confirm).toHaveBeenCalledWith('c1', { mode: 'watch', category_id: null })
  })

  it('confirms as a bill with the category picked for it', async () => {
    vi.mocked(subscriptions.candidates).mockResolvedValue([candidate])
    vi.mocked(subscriptions.confirm).mockResolvedValue({} as never)
    vi.mocked(categories.list).mockResolvedValue([
      { id: 'cat1', name: 'Software & Services', group_id: null } as never,
    ])
    const { user } = renderWithProviders(<DetectedSubscriptions />)

    await user.click(await screen.findByRole('button', { name: /no category/i }))
    await user.click(await screen.findByText('Software & Services'))
    await user.click(screen.getByRole('button', { name: t('recurring.subscriptions.trackAsBill') }))

    expect(subscriptions.confirm).toHaveBeenCalledWith('c1', { mode: 'bill', category_id: 'cat1' })
  })

  it('fills in one category for every checked candidate at once', async () => {
    vi.mocked(subscriptions.candidates).mockResolvedValue([
      candidate,
      { ...candidate, id: 'c2', display_name: 'Spotify' },
    ])
    vi.mocked(subscriptions.confirm).mockResolvedValue({} as never)
    vi.mocked(categories.list).mockResolvedValue([
      { id: 'cat1', name: 'Entertainment', group_id: null } as never,
    ])
    const { user } = renderWithProviders(<DetectedSubscriptions />)

    await screen.findByText('NETFLIX.COM')
    await user.click(screen.getByRole('checkbox', { name: t('recurring.selectRow', { description: 'NETFLIX.COM' }) }))
    await user.click(screen.getByRole('checkbox', { name: t('recurring.selectRow', { description: 'Spotify' }) }))
    expect(screen.getByText(t('recurring.selectedCount', { count: 2 }))).toBeInTheDocument()

    // The bulk toolbar's own picker is the first "No category" trigger on
    // the page — the two rows underneath have one each too.
    await user.click(screen.getAllByRole('button', { name: /no category/i })[0])
    await user.click(await screen.findByText('Entertainment'))
    await user.click(screen.getByRole('button', { name: t('recurring.applyToSelected') }))

    // The bulk toolbar is gone; each row now carries the picked category on
    // its own confirm click.
    expect(screen.queryByText(t('recurring.selectedCount', { count: 2 }))).not.toBeInTheDocument()
    const trackButtons = screen.getAllByRole('button', { name: t('recurring.subscriptions.trackAsBill') })
    await user.click(trackButtons[0])
    expect(subscriptions.confirm).toHaveBeenCalledWith('c1', { mode: 'bill', category_id: 'cat1' })
    await user.click(trackButtons[1])
    expect(subscriptions.confirm).toHaveBeenCalledWith('c2', { mode: 'bill', category_id: 'cat1' })
  })

  it('declines', async () => {
    vi.mocked(subscriptions.candidates).mockResolvedValue([candidate])
    vi.mocked(subscriptions.decline).mockResolvedValue(undefined)
    const { user } = renderWithProviders(<DetectedSubscriptions />)

    await user.click(await screen.findByRole('button', { name: t('recurring.subscriptions.notRecurring') }))

    expect(subscriptions.decline).toHaveBeenCalledWith('c1')
  })
})

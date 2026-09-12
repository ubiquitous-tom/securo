import { describe, expect, it, vi, beforeEach } from 'vitest'
import { screen } from '@testing-library/react'

import { renderWithProviders, t } from '@/test/utils'
import { PriceChangeBadge } from './price-change-badge'
import { subscriptions } from '@/lib/api'
import type { RecurringTransaction } from '@/types'

vi.mock('@/lib/api', () => ({
  subscriptions: { acknowledgePriceChange: vi.fn() },
}))

function bill(overrides: Partial<RecurringTransaction> = {}) {
  return {
    id: 'r1',
    description: 'Netflix',
    amount: 44.9,
    currency: 'BRL',
    is_subscription: true,
    previous_amount: 39.9,
    last_price_change_at: '2026-06-05T12:00:00Z',
    price_change_acknowledged_at: null,
    ...overrides,
  } as RecurringTransaction
}

const wasLabel = t('recurring.subscriptions.priceChanged', { amount: '39.90' })

describe('PriceChangeBadge', () => {
  beforeEach(() => vi.clearAllMocks())

  it('shows the old price when the change is unacknowledged', () => {
    renderWithProviders(<PriceChangeBadge recurring={bill()} />)
    expect(screen.getByText(wasLabel)).toBeInTheDocument()
  })

  it('is absent once acknowledged', () => {
    const { container } = renderWithProviders(
      <PriceChangeBadge
        recurring={bill({ price_change_acknowledged_at: '2026-06-06T12:00:00Z' })}
      />,
    )
    expect(container).toBeEmptyDOMElement()
  })

  it('is absent when the price never changed', () => {
    const { container } = renderWithProviders(
      <PriceChangeBadge
        recurring={bill({ last_price_change_at: null, previous_amount: null })}
      />,
    )
    expect(container).toBeEmptyDOMElement()
  })

  it('reappears when the price changes again after an acknowledgement', () => {
    renderWithProviders(
      <PriceChangeBadge
        recurring={bill({
          price_change_acknowledged_at: '2026-05-01T00:00:00Z',
          last_price_change_at: '2026-06-05T12:00:00Z',
        })}
      />,
    )
    expect(screen.getByText(wasLabel)).toBeInTheDocument()
  })

  it('dismisses', async () => {
    vi.mocked(subscriptions.acknowledgePriceChange).mockResolvedValue({} as never)
    const { user } = renderWithProviders(<PriceChangeBadge recurring={bill()} />)

    await user.click(
      screen.getByRole('button', { name: t('recurring.subscriptions.dismissPriceChange') }),
    )

    expect(subscriptions.acknowledgePriceChange).toHaveBeenCalledWith('r1')
  })
})

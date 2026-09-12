/**
 * "This got more expensive", derived rather than stored.
 *
 * Two timestamps decide whether to show: the badge is visible when the last
 * change is newer than the last acknowledgement. A stored boolean would need
 * clearing on every new change and would eventually disagree with the dates.
 */
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'

import { subscriptions } from '@/lib/api'
import type { RecurringTransaction } from '@/types'

export function PriceChangeBadge({ recurring }: { recurring: RecurringTransaction }) {
  const { t } = useTranslation()
  const queryClient = useQueryClient()

  const acknowledge = useMutation({
    mutationFn: () => subscriptions.acknowledgePriceChange(recurring.id),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['recurring'] }),
  })

  const changedAt = recurring.last_price_change_at
  if (!changedAt || recurring.previous_amount == null) return null
  const seenAt = recurring.price_change_acknowledged_at
  if (seenAt && new Date(seenAt) >= new Date(changedAt)) return null

  return (
    <span className="ml-2 inline-flex items-center gap-1 rounded-full bg-amber-50 px-2 py-0.5 text-[11px] font-medium text-amber-700 border border-amber-100">
      <span aria-hidden="true">↑</span>
      <span>
        {t('recurring.subscriptions.priceChanged', {
          amount: Number(recurring.previous_amount).toFixed(2),
        })}
      </span>
      <button
        type="button"
        aria-label={t('recurring.subscriptions.dismissPriceChange')}
        onClick={() => acknowledge.mutate()}
        disabled={acknowledge.isPending}
        className="opacity-70 hover:opacity-100 disabled:opacity-40"
      >
        ×
      </button>
    </span>
  )
}

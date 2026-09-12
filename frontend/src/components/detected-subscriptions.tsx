/**
 * Proposals, not decisions.
 *
 * The card is absent rather than empty when there is nothing pending: a
 * permanent "no subscriptions detected" panel is a thing to scroll past
 * forever, and the scan button lives on the Recurring page header instead.
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { toast } from 'sonner'

import { Button } from '@/components/ui/button'
import { subscriptions } from '@/lib/api'
import { formatCurrency } from '@/lib/format'
import type { SubscriptionCandidate } from '@/types'

export function DetectedSubscriptions() {
  const { t, i18n } = useTranslation()
  // The UI language, not `useDisplayLocale`: that hook reads the auth context
  // and an admin setting, and a proposal card is not worth those providers.
  const locale = i18n.language === 'en' ? 'en-US' : i18n.language
  const queryClient = useQueryClient()

  const { data: candidates = [] } = useQuery<SubscriptionCandidate[]>({
    queryKey: ['subscription-candidates'],
    queryFn: subscriptions.candidates,
  })

  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: ['subscription-candidates'] })
    void queryClient.invalidateQueries({ queryKey: ['recurring'] })
  }

  const confirm = useMutation({
    mutationFn: ({ id, mode }: { id: string; mode: 'bill' | 'watch'; name: string }) =>
      subscriptions.confirm(id, { mode }),
    onSuccess: (_data, { name }) => {
      invalidate()
      toast.success(t('recurring.subscriptions.confirmed', { name }))
    },
    onError: () => toast.error(t('common.error')),
  })
  const decline = useMutation({
    mutationFn: ({ id }: { id: string; name: string }) => subscriptions.decline(id),
    onSuccess: (_data, { name }) => {
      invalidate()
      toast.success(t('recurring.subscriptions.declined', { name }))
    },
    onError: () => toast.error(t('common.error')),
  })

  if (candidates.length === 0) return null

  const pending = confirm.isPending || decline.isPending

  return (
    <div
      data-testid="detected-subscriptions"
      className="bg-card rounded-xl border border-border shadow-sm overflow-hidden mb-4"
    >
      <div className="px-4 sm:px-5 py-4 border-b border-border">
        <p className="text-sm font-semibold text-foreground">
          {t('recurring.subscriptions.title')}
        </p>
        <p className="text-xs text-muted-foreground mt-1">
          {t('recurring.subscriptions.subtitle')}
        </p>
      </div>
      <ul>
        {candidates.map((candidate) => (
          <li
            key={candidate.id}
            className="px-4 sm:px-5 py-3 border-b border-border last:border-0 flex flex-wrap items-center justify-between gap-3"
          >
            <div className="min-w-0">
              <p className="truncate text-sm font-medium text-foreground">
                {candidate.display_name}
              </p>
              <p className="text-xs text-muted-foreground">
                {t('recurring.subscriptions.evidence', {
                  count: candidate.occurrence_count,
                  since: new Date(candidate.first_seen + 'T00:00:00').toLocaleDateString(
                    locale,
                    { month: 'short', year: 'numeric' },
                  ),
                  days: candidate.median_interval_days,
                })}
                {' · '}
                {t('recurring.subscriptions.amountStability', {
                  percent: Math.round((1 - candidate.scores.amount_stability) * 100),
                })}
              </p>
              <p className="text-xs text-muted-foreground tabular-nums">
                {formatCurrency(candidate.latest_amount, candidate.currency, locale)}
                {' · '}
                {t(`recurring.${candidate.cadence}`)}
              </p>
            </div>
            <div className="flex flex-wrap gap-2">
              <Button
                size="sm"
                className="h-8"
                disabled={pending}
                onClick={() =>
                  confirm.mutate({
                    id: candidate.id,
                    mode: 'bill',
                    name: candidate.display_name,
                  })
                }
              >
                {t('recurring.subscriptions.trackAsBill')}
              </Button>
              <Button
                size="sm"
                variant="outline"
                className="h-8"
                disabled={pending}
                title={t('recurring.subscriptions.watchOnlyHint')}
                onClick={() =>
                  confirm.mutate({
                    id: candidate.id,
                    mode: 'watch',
                    name: candidate.display_name,
                  })
                }
              >
                {t('recurring.subscriptions.watchOnly')}
              </Button>
              <Button
                size="sm"
                variant="ghost"
                className="h-8 text-muted-foreground"
                disabled={pending}
                onClick={() =>
                  decline.mutate({ id: candidate.id, name: candidate.display_name })
                }
              >
                {t('recurring.subscriptions.notRecurring')}
              </Button>
            </div>
          </li>
        ))}
      </ul>
    </div>
  )
}

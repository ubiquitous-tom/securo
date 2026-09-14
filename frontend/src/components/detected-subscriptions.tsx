/**
 * Proposals, not decisions.
 *
 * The card is absent rather than empty when there is nothing pending: a
 * permanent "no subscriptions detected" panel is a thing to scroll past
 * forever, and the scan button lives on the Recurring page header instead.
 */
import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { toast } from 'sonner'

import { Button } from '@/components/ui/button'
import { CategorySelect } from '@/components/category-select'
import { getAccountName } from '@/lib/account-utils'
import { accounts as accountsApi, categories as categoriesApi, categoryGroups as categoryGroupsApi, subscriptions } from '@/lib/api'
import { formatCurrency } from '@/lib/format'
import type { Account, SubscriptionCandidate } from '@/types'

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

  // Which account a charge hits is half of recognising it: a bare "Interest" or
  // "MONTHLY SERVICE FEE" says nothing, the same line against "Apple Card" says
  // everything. Same key the rest of the app uses, so this is a cache read.
  const { data: accounts = [] } = useQuery<Account[]>({
    queryKey: ['accounts'],
    queryFn: () => accountsApi.list(),
  })
  const accountNames = new Map(accounts.map((a) => [a.id, getAccountName(a)]))

  // A bill confirmed with no category is invisible to every screen that
  // groups by category — including its own projected occurrences on the
  // dashboard, which is what sent us here. Picking one is now part of
  // answering the proposal, not a separate edit afterwards.
  const { data: categoryList = [] } = useQuery({
    queryKey: ['categories'],
    queryFn: categoriesApi.list,
  })
  const { data: categoryGroupList = [] } = useQuery({
    queryKey: ['category-groups'],
    queryFn: categoryGroupsApi.list,
  })
  const [categoryByCandidate, setCategoryByCandidate] = useState<Record<string, string>>({})
  // Several candidates are often the same real-world category (three Amazon
  // seller tools, three streaming services) — check them once and fill in
  // one category for all of them, instead of picking it per row.
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set())
  const [bulkCategoryId, setBulkCategoryId] = useState('')

  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: ['subscription-candidates'] })
    void queryClient.invalidateQueries({ queryKey: ['recurring'] })
  }

  const confirm = useMutation({
    mutationFn: ({ id, mode, category_id }: { id: string; mode: 'bill' | 'watch'; category_id: string | null; name: string }) =>
      subscriptions.confirm(id, { mode, category_id }),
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
      {selectedIds.size > 0 && (
        <div className="px-4 sm:px-5 py-2.5 border-b border-border bg-muted/40 flex flex-wrap items-center gap-2">
          <span className="text-xs font-medium text-muted-foreground">
            {t('recurring.selectedCount', { count: selectedIds.size })}
          </span>
          <CategorySelect
            value={bulkCategoryId}
            onChange={setBulkCategoryId}
            categories={categoryList}
            groups={categoryGroupList}
            allowNone
            className="h-8 max-w-56"
            placeholder={t('transactions.selectCategory')}
          />
          <Button
            size="sm"
            className="h-8"
            onClick={() => {
              setCategoryByCandidate((prev) => {
                const next = { ...prev }
                for (const id of selectedIds) next[id] = bulkCategoryId
                return next
              })
              setSelectedIds(new Set())
              setBulkCategoryId('')
            }}
          >
            {t('recurring.applyToSelected')}
          </Button>
          <Button
            size="sm"
            variant="ghost"
            className="h-8 text-muted-foreground"
            onClick={() => setSelectedIds(new Set())}
          >
            {t('recurring.clearSelection')}
          </Button>
        </div>
      )}
      <ul>
        {candidates.map((candidate) => (
          <li
            key={candidate.id}
            className="px-4 sm:px-5 py-3 border-b border-border last:border-0 flex flex-col gap-2"
          >
            <div className="min-w-0 flex items-start gap-2">
              <input
                type="checkbox"
                className="h-4 w-4 mt-0.5 rounded border-border shrink-0"
                checked={selectedIds.has(candidate.id)}
                onChange={(e) =>
                  setSelectedIds((prev) => {
                    const next = new Set(prev)
                    if (e.target.checked) next.add(candidate.id)
                    else next.delete(candidate.id)
                    return next
                  })
                }
                aria-label={t('recurring.selectRow', { description: candidate.display_name })}
              />
              <div className="min-w-0 flex-1">
              <p
                className="truncate text-sm font-medium text-foreground"
                title={candidate.display_name}
              >
                {candidate.display_name}
                {accountNames.has(candidate.account_id ?? '') && (
                  <span className="font-normal text-muted-foreground">
                    {' · '}
                    {accountNames.get(candidate.account_id ?? '')}
                  </span>
                )}
              </p>
              {/* The bank's own words, kept because the headline is now the
                  payee: "Fidelity" is friendlier than the descriptor for a
                  bill and useless for "REINVESTMENT … CASH RESERVES (FDRXX)".
                  The API sends this only when it differs. */}
              {candidate.descriptor && (
                <p
                  className="truncate text-xs text-muted-foreground"
                  title={candidate.descriptor}
                >
                  {candidate.descriptor}
                </p>
              )}
              <p className="truncate text-xs text-muted-foreground">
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
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <CategorySelect
                value={categoryByCandidate[candidate.id] ?? ''}
                onChange={(value) =>
                  setCategoryByCandidate((prev) => ({ ...prev, [candidate.id]: value }))
                }
                categories={categoryList}
                groups={categoryGroupList}
                allowNone
                className="h-8 max-w-56"
                placeholder={t('transactions.selectCategory')}
              />
              <div className="flex shrink-0 gap-2 ml-auto">
                <Button
                  size="sm"
                  className="h-8"
                  disabled={pending}
                  onClick={() =>
                    confirm.mutate({
                      id: candidate.id,
                      mode: 'bill',
                      category_id: categoryByCandidate[candidate.id] || null,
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
                      category_id: categoryByCandidate[candidate.id] || null,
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
            </div>
          </li>
        ))}
      </ul>
    </div>
  )
}

"""Read-only owner-scoped recorded movement; never bank reconciliation."""
import contextlib
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pydantic import BaseModel, ConfigDict, Field, model_validator
from services.database import get_connection
from services.principal import CustomerPrincipal

IST = timezone(timedelta(hours=5, minutes=30))
class TransactionNotFound(LookupError): pass


class TransactionFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")
    start_date: date | None = None
    end_date: date | None = None
    min_amount: Decimal | None = Field(default=None, ge=0, le=1000000000, max_digits=14, decimal_places=2)
    max_amount: Decimal | None = Field(default=None, ge=0, le=1000000000, max_digits=14, decimal_places=2)
    min_exclusive: bool = False
    max_exclusive: bool = False
    merchant: str | None = Field(default=None, max_length=160)
    category: str | None = Field(default=None, max_length=80)
    transaction_type: str | None = Field(default=None, pattern=r"^(DEBIT|CREDIT)$")
    transaction_ref: str | None = Field(default=None, pattern=r"^TR-[A-F0-9]{48}$")
    account_ref: str | None = Field(default=None, pattern=r"^VSA-[A-F0-9]{24}$")
    limit: int = Field(default=20, ge=1, le=100)
    largest_count: int = Field(default=5, ge=1, le=20)
    compare_start: date | None = None
    compare_end: date | None = None

    @model_validator(mode="after")
    def ordered(self):
        for start,end in ((self.start_date,self.end_date),(self.compare_start,self.compare_end)):
            if (start is None)!=(end is None) or (start and start>end):
                raise ValueError("Supply an ordered pair of start/end dates.")
        if self.min_amount is not None and self.max_amount is not None and self.min_amount>self.max_amount:
            raise ValueError("Minimum exceeds maximum.")
        return self


def money(v): return format(v.quantize(Decimal('.01'),rounding=ROUND_HALF_UP),'.2f')

def calendar_day(raw):
    value=datetime.fromisoformat(str(raw).replace('Z','+00:00'))
    return (value.astimezone(IST).date(),False) if value.tzinfo else (value.date(),True)


def transaction_report(principal, payload=None):
    filters=TransactionFilters.model_validate(payload or {})
    if not isinstance(principal,CustomerPrincipal) or principal.expires_at<=datetime.now(timezone.utc):
        raise PermissionError('Authentication required.')
    with contextlib.closing(get_connection()) as conn:
        conn.execute('PRAGMA query_only=ON');conn.execute('BEGIN')
        if conn.execute('SELECT 1 FROM revoked_sessions WHERE session_id=?',(str(principal.session_id),)).fetchone():
            raise PermissionError('Authentication required.')
        session=conn.execute('SELECT revoked_at FROM auth_sessions WHERE session_id=?',(str(principal.session_id),)).fetchone()
        if session and session[0]:raise PermissionError('Authentication required.')
        has_pm=bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='transaction_payment_metadata'").fetchone())
        pm_sel=",COALESCE(pm.payment_method,'UNKNOWN') AS payment_method" if has_pm else ",'UNKNOWN' AS payment_method"
        pm_join="LEFT JOIN transaction_payment_metadata pm ON pm.transaction_id=t.transaction_id" if has_pm else ""
        if filters.account_ref:
            owned_acct=conn.execute('''SELECT 1 FROM accounts a
                JOIN customers c ON c.customer_id=a.customer_id
                JOIN account_public_refs apr ON apr.account_id=a.account_id
                WHERE c.customer_key=? AND apr.account_ref=?''',(principal.customer_key,filters.account_ref)).fetchone()
            if not owned_acct:
                raise TransactionNotFound('Account not found.')
            rows=conn.execute(f'''SELECT t.*,p.transaction_ref{pm_sel} FROM transactions t
                JOIN accounts a ON a.account_id=t.account_id JOIN customers c ON c.customer_id=a.customer_id
                JOIN account_public_refs apr ON apr.account_id=a.account_id
                LEFT JOIN transaction_public_refs p ON p.transaction_id=t.transaction_id
                {pm_join}
                WHERE c.customer_key=? AND apr.account_ref=? ORDER BY t.transaction_date DESC,t.transaction_id DESC''',(principal.customer_key,filters.account_ref)).fetchall()
        else:
            rows=conn.execute(f'''SELECT t.*,p.transaction_ref{pm_sel} FROM transactions t
                JOIN accounts a ON a.account_id=t.account_id JOIN customers c ON c.customer_id=a.customer_id
                LEFT JOIN transaction_public_refs p ON p.transaction_id=t.transaction_id
                {pm_join}
                WHERE c.customer_key=? ORDER BY t.transaction_date DESC,t.transaction_id DESC''',(principal.customer_key,)).fetchall()
        if filters.transaction_ref and not any(r['transaction_ref']==filters.transaction_ref for r in rows):
            raise TransactionNotFound('Transaction not found.')
        result=_report(rows,filters)
        if filters.compare_start:
            comparison=filters.model_copy(update={'start_date':filters.compare_start,'end_date':filters.compare_end,'compare_start':None,'compare_end':None})
            other=_report(rows,comparison)
            result['comparison']={'period':{'start_date':comparison.start_date.isoformat(),'end_date':comparison.end_date.isoformat()},
                                  'summary':other['summary'],'limitations':other['limitations'],
                                  'debit_difference':money(Decimal(result['summary']['total_debits'])-Decimal(other['summary']['total_debits']))}
            result['comparison']['limitations'].append('Comparison periods are explicit calendar windows; a month-to-date period is not normalized to the length of the complete prior month.')
        return result


def _report(rows,f):
    matches=[];successful=[];uncertain=0;unzone=0;reversals=0;excluded=0
    for row in rows:
        if f.transaction_ref and row['transaction_ref']!=f.transaction_ref:continue
        if f.merchant and f.merchant.casefold() not in str(row['merchant'] or '').casefold():continue
        if f.category and f.category.casefold()!=str(row['category'] or '').casefold():continue
        if f.transaction_type and row['transaction_type']!=f.transaction_type:continue
        try:
            amount=Decimal(str(row['amount']))
            if not amount.is_finite() or amount<0 or amount>1000000000:raise ValueError()
            amount=amount.quantize(Decimal('.01'),rounding=ROUND_HALF_UP)
            day,naive=calendar_day(row['transaction_date'])
        except (ValueError,InvalidOperation,TypeError,OverflowError):
            uncertain+=1;continue
        if f.start_date and not f.start_date<=day<=f.end_date:continue
        if f.min_amount is not None and (amount<f.min_amount or (f.min_exclusive and amount==f.min_amount)):continue
        if f.max_amount is not None and (amount>f.max_amount or (f.max_exclusive and amount==f.max_amount)):continue
        unzone+=int(naive)
        reversal=(str(row['status']).upper() in {'REVERSED','REVERSAL'} or str(row['category']).upper()=='REVERSAL'
                  or bool(re.match(r'^\s*(?:reversal|reversed)\b',str(row['description'] or ''),re.I)))
        included=str(row['status']).upper()=='SUCCESS' and row['transaction_type'] in {'DEBIT','CREDIT'} and not reversal
        pm_val=str(row['payment_method'] if 'payment_method' in row.keys() and row['payment_method'] else 'UNKNOWN').strip().upper()
        item={'transaction_ref':row['transaction_ref'],'transaction_date':str(row['transaction_date']),
              'calendar_date':day.isoformat(),'date_basis':'UNZONED_RECORDED_CALENDAR_ASSUMPTION' if naive else 'OFFSET_CONVERTED_TO_IST',
              'amount':money(amount),'merchant':row['merchant'],'category':row['category'],
              'transaction_type':row['transaction_type'],'status':row['status'],'payment_method':pm_val,'included_in_metrics':included}
        matches.append(item)
        if included:successful.append(item)
        else:excluded+=1
        reversals+=int(reversal)
    matches.sort(key=lambda r:(r['calendar_date'],r['transaction_date']),reverse=True)
    debit=[r for r in successful if r['transaction_type']=='DEBIT'];credit=[r for r in successful if r['transaction_type']=='CREDIT']
    total_debit=sum((Decimal(r['amount']) for r in debit),Decimal(0));total_credit=sum((Decimal(r['amount']) for r in credit),Decimal(0))
    def grouped(items,key):
        groups={}
        for r in items:
            label=key(r);groups[label]=groups.get(label,Decimal(0))+Decimal(r['amount'])
        return [{'group':k,'amount':money(v)} for k,v in sorted(groups.items(),key=lambda x:(-x[1],x[0]))]
    warnings=['Recorded transaction movement is not independently verified historical bank balance reconciliation. No reliable opening-balance snapshot exists; no opening or closing balance is inferred from the current REAL balance.',
              'Payment methods/network identifiers are UNKNOWN; no UPI/IMPS/NEFT/RRN/UTR/VPA metadata is inferred.',
              'SUCCESS only in metrics. Pending/failed/reversed and explicit reversal entries are excluded. Original/reversal linkage is absent; final settlement and completeness cannot be independently established.']
    if unzone:warnings.append(f'{unzone} unzoned records use their recorded calendar date as an explicitly unverified IST calendar assumption; aware timestamps are converted to IST. No verified instant is assigned to unzoned records.')
    if uncertain:warnings.append(f'{uncertain} candidate records with invalid dates/amounts were omitted; period totals may be incomplete.')
    if any(r['transaction_ref'] is None for r in matches):warnings.append('Some records lack an opaque reference; this read did not create one.')
    dates=sorted(r['calendar_date'] for r in successful)
    return {'timezone':'Asia/Kolkata','currency':'INR','filters':f.model_dump(mode='json'),
            'summary':{'total_debits':money(total_debit),'total_credits':money(total_credit),'net_movement':money(total_credit-total_debit),
                       'successful_count':len(successful),'matching_count':len(matches),'excluded_status_or_reversal_count':excluded,'reversal_entry_count':reversals,
                       'average_successful_amount':money((total_debit+total_credit)/len(successful)) if successful else '0.00'},
            'category_spending':grouped(debit,lambda r:r['category'] or 'UNKNOWN'),
            'merchant_spending':grouped(debit,lambda r:r['merchant'] or 'UNKNOWN'),
            'daily_spending':sorted(grouped(debit,lambda r:r['calendar_date']),key=lambda r:r['group']),
            'weekly_spending':sorted(grouped(debit,lambda r:(date.fromisoformat(r['calendar_date'])-timedelta(days=date.fromisoformat(r['calendar_date']).weekday())).isoformat()),key=lambda r:r['group']),
            'largest_transactions':sorted(successful,key=lambda r:Decimal(r['amount']),reverse=True)[:f.largest_count],
            'transactions':matches[:f.limit],'results_truncated':len(matches)>f.limit,
            'movement':{'opening_transaction_date':dates[0] if dates else None,'closing_transaction_date':dates[-1] if dates else None,
                        'total_recorded_credits':money(total_credit),'total_recorded_debits':money(total_debit),'net_recorded_movement':money(total_credit-total_debit),
                        'contributors':successful[:f.limit],'contributors_truncated':len(successful)>f.limit,'historical_balance_verified':False},
            'limitations':warnings}

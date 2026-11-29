"""Native deterministic search/reporting; legacy risk/support routes retain priority."""
import re
from uuid import uuid4
from backend.api_models import ToolExecutionResult
from services.transaction_intelligence_parser import parse_transaction_query, Clarification
from services.transaction_intelligence_service import TransactionNotFound

def transaction_turn(principal,text,language,execute):
    query=text.casefold()
    if re.search(r'fraud|suspicious|scam|risk|investigat|unrecogni|unauthori|duplicate|dispute|chargeback|support|ticket|complaint|loan|card|financial overview|complete financial|spending summary|savings rate|\bipos?\b',query):return None
    if re.search(r'\b(?:last|latest|most\s+recent)\s+upi\s+(?:transactions?|payments?)\b|\bupi\s+(?:payments?|transactions?)\s+(?:yesterday|today)\b',query):return None
    if re.search(r'\b(?:last|recent|latest|past|previous)\s+(?:\d+|five|5|ten|10|three|3|two|2|four|4)\s+(?:recent\s+)?transactions?\b',query):return None
    if re.search(r'\b(?:explain|describe)\b.{0,35}\b(?:largest|highest|biggest)\s+transaction\b',query):return None
    if re.search(r'failed|pending|reversed|declined|unsuccessful|\bthere\b|that merchant|that store',query):return None
    if re.search(r'which merchant|top merchants?|spen[dt] (?:the )?most with|highest spending category',query):return None
    if re.search(r'not received|not receive|deducted|debited but|stuck|issue|problem|नहीं मिला|ಕಡಿತ|ತಲುಪಿಲ್ಲ',query):return None
    advanced=re.search(r'yesterday|today|last week|this week|last month|this month|\d{4}-\d{2}-\d{2}|january|february|march|april|may|june|july|august|september|october|november|december|largest|balance.*chang|आज|कल|ನಿನ್ನೆ|ಇಂದು|ಕಳೆದ|ಈ ತಿಂಗಳು|पिछले|इस महीने',query)
    merchant_search=re.search(r'\b(?:find|show|list)\b.*\b(?:at(?!\s+(?:least|most)\b)|to|merchant)\b',query)
    if not advanced and not merchant_search:return None
    if not re.search(r'\b(?:show|find|list|how much|what did|why did|compare)\b|आज|कल|ನಿನ್ನೆ|ಇಂದು|ವಹಿವಾಟು|खर्च|ಖರ್ಚು',query):return None
    if not re.search(r'transaction|payment|spen[dt]|expenses|balance.*chang|लेनदेन|खर्च|ವಹಿವಾಟು|ಖರ್ಚು',query):return None
    # Preserve established unfiltered history/overview tool contracts.
    if re.fullmatch(r'(?:(?:show|list) )?(?:my )?(?:latest|recent|last)(?: (?:\d+|five|ten))? transactions[.!?]?',query):return None
    if not re.search(r'yesterday|today|last week|this week|last month|this month|january|february|march|april|may|june|july|august|september|october|november|december|\d|debit|credit|above|below|between|largest|groceries|food|amazon|merchant|balance.*chang|लेनदेन|खर्च|ವಹಿವಾಟು|ಖರ್ಚು|upi|at |to ',query):return None
    intro={'hi-IN':'यह दर्ज लेनदेन का सारांश है, सत्यापित बैंक शेष का मिलान नहीं। ',
           'kn-IN':'ಇದು ದಾಖಲಾದ ವಹಿವಾಟಿನ ಸಾರಾಂಶ; ಪರಿಶೀಲಿಸಿದ ಬ್ಯಾಂಕ್ ಶಿಲ್ಕಿನ ಹೊಂದಾಣಿಕೆ ಅಲ್ಲ. '}.get(language,'Recorded transaction intelligence; not verified bank balance reconciliation. ')
    try:
        filters=parse_transaction_query(text)
        result=execute('transaction_intelligence',principal,filters.model_dump(mode='json'))
    except Clarification as exc:return intro+str(exc),[],None
    except TransactionNotFound:return intro+'Transaction not found for this signed-in customer.',[],None
    period=(str(filters.start_date)+' through '+str(filters.end_date)) if filters.start_date else 'all recorded history'
    summary=result['summary'];response=intro+f"Period: {period} (IST calendar). Successful debits INR {summary['total_debits']}; credits INR {summary['total_credits']}; net recorded movement INR {summary['net_movement']}; {summary['successful_count']} successful transactions. "
    rows=result['largest_transactions'] if 'largest' in query else result['transactions']
    for row in rows[:10]:response+=f"{row['calendar_date']}: {row['merchant'] or 'Unknown merchant'} INR {row['amount']} ({row['status']}). "
    if result.get('comparison'):response+='Comparison debit spending INR '+result['comparison']['summary']['total_debits']+'; difference INR '+result['comparison']['debit_difference']+'. '
    response+=' '.join(result['limitations'])
    if result['results_truncated']:response+='Displayed history is truncated; totals cover all matching valid records.'
    return response,[ToolExecutionResult(tool_call_id=uuid4(),tool_name='transaction_intelligence',status='succeeded',summary='Read-only transaction report',data=result)],None

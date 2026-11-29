"""Deterministic calendar/amount parsing; unsupported ambiguity asks for clarification."""
import calendar
import re
from datetime import date, datetime, timedelta
from services.transaction_intelligence_service import IST, TransactionFilters

class Clarification(ValueError): pass

MONTHS={name.lower():i for i in range(1,13) for name in (calendar.month_name[i],calendar.month_abbr[i])}

def parse_transaction_query(text, *, today=None):
    day=today or datetime.now(IST).date()
    query=text.casefold()
    if re.search(r'\b(?:failed|pending|reversed|declined|unsuccessful)\b',query):
        raise Clarification('Use the existing status-specific transaction history view. Intelligence metrics include SUCCESS only; no status filter was silently applied.')
    if re.search(r'\b(?:tomorrow|next week|next month|last few)\b',query) or 'कल' in query:
        raise Clarification('Please specify the intended dates explicitly in YYYY-MM-DD format.')
    for old,new in {'कल':'yesterday','आज':'today','पिछले सप्ताह':'last week','पिछले महीने':'last month',
                    'इस महीने':'this month','लेनदेन':'transactions','खर्च':'spending',
                    'ನಿನ್ನೆ':'yesterday','ಇಂದು':'today','ಕಳೆದ ವಾರ':'last week','ಕಳೆದ ತಿಂಗಳು':'last month',
                    'ಈ ತಿಂಗಳು':'this month','ವಹಿವಾಟು':'transactions','ಖರ್ಚು':'spending'}.items():
        query=query.replace(old,new)
    args={};periods=[]
    if re.search(r'\b(?:upi|imps|neft|rrn|utr|vpa)\b',query):
        raise Clarification('Payment-network metadata is not recorded. I can search by merchant, date or amount, but cannot confirm a UPI/IMPS/NEFT payment. Please request a merchant-only search.')
    if re.search(r'\b(?:recently|lately|few days|sometime)\b',query) or re.search(r'\d{1,2}/\d{1,2}',query):
        raise Clarification('Please provide an explicit ISO date range (YYYY-MM-DD to YYYY-MM-DD).')
    first=day.replace(day=1);prior_end=first-timedelta(days=1)
    if 'yesterday' in query:periods.append((day-timedelta(days=1),day-timedelta(days=1)))
    if 'today' in query:periods.append((day,day))
    if 'last week' in query:
        monday=day-timedelta(days=day.weekday());periods.append((monday-timedelta(days=7),monday-timedelta(days=1)))
    if 'this week' in query:periods.append((day-timedelta(days=day.weekday()),day))
    if 'last month' in query:periods.append((prior_end.replace(day=1),prior_end))
    if 'this month' in query:periods.append((first,day))
    dates=re.findall(r'\b\d{4}-\d{2}-\d{2}\b',query)
    if re.search(r'\d{4}-\d',query) and not dates:raise Clarification('Use complete YYYY-MM-DD dates.')
    try:
        if dates:
            if len(dates)>2:raise Clarification('Choose one date or one date range.')
            periods.append((date.fromisoformat(dates[0]),date.fromisoformat(dates[-1])))
    except ValueError:
        raise Clarification('The date is invalid. Use valid YYYY-MM-DD calendar dates.') from None
    names=re.findall(r'\b('+'|'.join(sorted(MONTHS,key=len,reverse=True))+r')\b',query)
    if names:
        years=re.findall(r'\b(?:19|20)\d{2}\b',query)
        if len(set(years))!=1 or dates or len(names)>2:
            raise Clarification('Please specify the month and year, or an explicit date range.')
        year=int(years[0]);start_month=MONTHS[names[0]];end_month=MONTHS[names[-1]]
        periods.append((date(year,start_month,1),date(year,end_month,calendar.monthrange(year,end_month)[1])))
    comparing='compare' in query or 'तुलना' in query or 'ಹೋಲಿಕೆ' in query
    if comparing:
        if not ('this month' in query and 'last month' in query):raise Clarification('For comparison, specify this month and last month.')
        periods=[(first,day)]
        args.update(compare_start=prior_end.replace(day=1),compare_end=prior_end)
    if len(periods)>1:raise Clarification('Please choose one unambiguous period.')
    if not periods and re.search(r'\b(?:days?|weeks?|months?|years?|monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b|\b(?:in|during)\s+20\d{2}\b',query):
        raise Clarification('Please specify an explicit date range for that calendar expression.')
    if periods:args.update(start_date=periods[0][0],end_date=periods[0][1])
    currency=r'(?:₹|rs\.?|inr)?\s*';number=r'(\d[\d,]*(?:\.\d{1,2})?)(?![\d.,a-z])'
    for token in re.findall(r'\d[\d,]*(?:\.\d+)?',query):
        integer=token.split('.')[0]
        if ',' in integer and not re.fullmatch(r'\d{1,3}(?:,\d{3})+|\d{1,2}(?:,\d{2})*,\d{3}',integer):
            raise Clarification('Use valid numeric currency grouping, for example 5,000 or 1,00,000.')
    between=re.search(r'between\s+'+currency+number+r'\s+and\s+'+currency+number,query)
    if 'between' in query and not dates and not between:
        raise Clarification('Specify two numeric amounts, or two explicit ISO dates.')
    if between:args.update(min_amount=between.group(1).replace(',',''),max_amount=between.group(2).replace(',',''))
    for pattern,key,exclusive in ((r'above|over|more than','min_amount',True),(r'below|under|less than','max_amount',True),
                                  (r'at least','min_amount',False),(r'at most','max_amount',False)):
        match=re.search(r'(?:'+pattern+r')\s+'+currency+number,query)
        if match:args.update({key:match.group(1).replace(',',''),key.replace('_amount','_exclusive'):exclusive})
    if re.search(r'(?:above|below|between|at least|at most)\s*[-−]',query) or re.search(r'\d+\.\d{3,}',query):
        raise Clarification('Enter nonnegative currency amounts with at most two decimal places.')
    for category in ('food','groceries','shopping','transport','utilities','health','fuel','subscription','income'):
        if re.search(r'\b'+category+r'\b',query):args['category']=category.upper()
    if re.search(r'\b(?:debit|payments?|spend|spent|spending|expenses?)\b',query):args['transaction_type']='DEBIT'
    if re.search(r'\bcredit(?:s)?\b',query):
        if args.get('transaction_type'):raise Clarification('Choose debit or credit, or omit the type to include both.')
        args['transaction_type']='CREDIT'
    merchant=re.search(r'\b(?:at|to|merchant)\s+["\']?([a-z][a-z0-9 &.-]*?)(?=["\']?(?:\s+(?:from|on|this|last|yesterday|today|above|below|between|in)\b|$))',query)
    if re.search(r'\bat\s+(?!least\b|most\b)',query) and not merchant:
        raise Clarification('Please supply the merchant in the explorer Merchant contains field or use a simple merchant-only search.')
    if merchant and merchant.group(1) not in ('least','most'):args['merchant']=merchant.group(1).strip()
    count=re.search(r'\b(?:my|top|largest|latest)\s+(\d+|five|ten)\b',query)
    if count:
        raw=count.group(1);n={'five':5,'ten':10}.get(raw,int(raw) if raw.isdigit() else 5)
        args['limit']=min(n,100);args['largest_count']=min(n,20)
    ref=re.search(r'\bTR-[A-Fa-f0-9]{48}\b',text)
    if ref:args['transaction_ref']=ref.group(0).upper()
    if 'TR-' in text and not ref:raise Clarification('Provide a valid opaque transaction reference.')
    if re.search(r'above|below|at least|at most',query) and not any(k in args for k in ('min_amount','max_amount')):
        raise Clarification('Please state the amount numerically, with at most two decimal places.')
    try:return TransactionFilters(**args)
    except ValueError:raise Clarification('Filters are invalid or reversed. Provide an ordered date/amount range.') from None

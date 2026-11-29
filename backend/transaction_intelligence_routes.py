from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from backend.auth import get_authenticated_principal
from services.transaction_intelligence_service import transaction_report, TransactionFilters, TransactionNotFound
from services.transaction_intelligence_parser import parse_transaction_query, Clarification

router=APIRouter(prefix='/api/v1/me/transactions',tags=['Transaction Intelligence'])
class NaturalQuery(BaseModel):
    model_config=ConfigDict(extra='forbid')
    query:str=Field(min_length=1,max_length=2000)

def _report(principal,filters):
    try:return transaction_report(principal,filters)
    except PermissionError:raise HTTPException(401,'Authentication required.') from None
    except TransactionNotFound:raise HTTPException(404,'Transaction not found.') from None

@router.post('/intelligence')
def structured(payload:TransactionFilters,principal=Depends(get_authenticated_principal)):
    return _report(principal,payload)

@router.post('/intelligence/query')
def natural(payload:NaturalQuery,principal=Depends(get_authenticated_principal)):
    try:filters=parse_transaction_query(payload.query)
    except Clarification as exc:return {'status':'CLARIFICATION_REQUIRED','message':str(exc)}
    return _report(principal,filters)

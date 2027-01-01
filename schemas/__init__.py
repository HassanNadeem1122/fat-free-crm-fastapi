# schemas/__init__.py
from .account import AccountCreate, AccountUpdate, AccountResponse, AccountList
from .contact import (
    ContactCreate,
    ContactUpdate,
    ContactResponse,
    ContactList,
    ContactOpportunities,
)
from .lead import LeadCreate, LeadUpdate, LeadResponse, LeadList, LeadConvert
from .opportunity import (
    OpportunityCreate,
    OpportunityUpdate,
    OpportunityResponse,
    OpportunityList,
    OpportunityDashboard,
)
from .task import TaskCreate, TaskUpdate, TaskResponse, TaskList, TaskTotals

__all__ = [
    "AccountCreate", "AccountUpdate", "AccountResponse", "AccountList",
    "ContactCreate", "ContactUpdate", "ContactResponse", "ContactList", "ContactOpportunities",
    "LeadCreate", "LeadUpdate", "LeadResponse", "LeadList", "LeadConvert",
    "OpportunityCreate", "OpportunityUpdate", "OpportunityResponse", "OpportunityList",
    "OpportunityDashboard",
    "TaskCreate", "TaskUpdate", "TaskResponse", "TaskList", "TaskTotals",
]

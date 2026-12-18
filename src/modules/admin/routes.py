"""Cross-tenant admin routes — all require ``role=admin``."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import suppress
from typing import TYPE_CHECKING, Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, File, Query, Request, UploadFile, status
from fastapi.responses import StreamingResponse

from src.modules.admin.controller import AdminController
from src.modules.dmc.deps import build_admin_service
from src.modules.admin.schema import (
    AdminCompanyCreate,
    AdminCompanyListResponse,
    AdminRegisterRequest,
    AdminUserListItem,
    AdminUserListParams,
    AdminUserListResponse,
    AdminUserUpdate,
)
from src.modules.admin.service import AdminService
from src.modules.agreements.controller import AgreementsController
from src.modules.agreements.notification_service import AgreementNotificationService
from src.modules.agreements.repository import AgreementEventsRepository, AgreementsRepository
from src.modules.agreements.schema import (
    AgreementListParams,
    AgreementListResponse,
    AgreementResponse,
    DownloadUrlResponse,
    ProgressResponse,
    TimelineResponse,
)
from src.modules.agreements.service import AgreementsService
from src.modules.auth.repository import AuthRepository, EmailVerificationRepository
from src.modules.auth.schema import MeResponse, RegisterResponse
from src.modules.auth.service import AuthService
from src.modules.billing.deps import build_billing_service
from src.modules.companies.compliance_review import build_compliance_review_service
from src.modules.companies.repository import CompaniesRepository
from src.modules.companies.schema import CompanyDocumentReject, CompanyResponse, CompanyUpdate
from src.modules.companies.service import CompaniesService
from src.modules.conversations.repository import ConversationMessagesRepository
from src.modules.opportunities.model import OpportunityType
from src.modules.opportunities.repository import OpportunitiesRepository
from src.modules.platform_settings.repository import PlatformSettingsRepository
from src.modules.opportunities.schema import (
    OpportunityListParams,
    OpportunityListResponse,
    OpportunityResponse,
    OpportunityUpdate,
)
from src.modules.opportunities.service import OpportunitiesService
from src.modules.notifications.deps import (
    build_admin_notification_campaigns_controller,
    build_admin_notification_groups_controller,
)
from src.modules.notifications.controller import (
    AdminNotificationCampaignsController,
    AdminNotificationGroupsController,
)
from src.modules.contract_sections.controller import AdminContractSectionsController
from src.modules.contract_sections.deps import build_admin_contract_sections_controller
from src.modules.contract_sections.model import SectionAppliesTo
from src.modules.contract_sections.schema import (
    ContractPreviewResponse,
    ContractSectionCreate,
    ContractSectionListResponse,
    ContractSectionReorder,
    ContractSectionResponse,
    ContractSectionUpdate,
    MinutaStructureResponse,
)
from src.modules.contract_proposals.controller import ContractProposalsController
from src.modules.contract_proposals.deps import build_admin_contract_proposals_controller
from src.modules.contract_proposals.schema import (
    ContractProposalListResponse,
    ContractProposalResponse,
)
from src.modules.notifications.repository import UserNotificationsRepository
from src.modules.notifications.schema import (
    NotificationCampaignCreate,
    NotificationCampaignListResponse,
    NotificationCampaignResponse,
    NotificationGroupCreate,
    NotificationGroupListResponse,
    NotificationGroupResponse,
    NotificationGroupUpdate,
)
from src.modules.blog.controller import AdminBlogController
from src.modules.blog.deps import build_admin_blog_controller
from src.modules.blog.schema import (
    BlogAdminListParams,
    BlogPdfImportResponse,
    BlogPostCreate,
    BlogPostListResponse,
    BlogPostResponse,
    BlogPostUpdate,
)
from src.modules.support.controller import AdminSupportController
from src.modules.support.deps import build_admin_support_controller, build_support_service
from src.modules.support.schema import (
    AdminSupportTicketListParams,
    SupportInternalNoteCreate,
    SupportMessageCreate,
    SupportMessageListResponse,
    SupportMessageResponse,
    SupportTicketAssign,
    SupportTicketDetailResponse,
    SupportTicketListResponse,
    SupportTicketResponse,
)
from src.modules.conversations.controller import AdminConversationsController
from src.modules.conversations.deps import build_admin_conversations_controller
from src.modules.conversations.schema import (
    AdminConversationListParams,
    ConversationDetailResponse,
    ConversationInternalNoteCreate,
    ConversationListResponse,
    ConversationMessageListResponse,
    ConversationMessageResponse,
)
from src.modules.users.repository import UsersRepository
from src.modules.users.schema import UserProfileResponse
from src.modules.users.service import UsersService
from src.modules.visual_signatures.deps import build_visual_signatures_service
from src.infrastructure.email import email_sender
from src.infrastructure.realtime.conversation_pubsub import (
    subscribe_conversation_admin,
    subscribe_conversation_thread,
)
from src.infrastructure.realtime.presence import PresenceService
from src.infrastructure.realtime.redis_pubsub import NotificationRealtimePublisher
from src.infrastructure.realtime.support_pubsub import (
    subscribe_support_admin,
    subscribe_support_ticket,
)
from src.shared.dependencies.auth import CurrentUserDep
from src.shared.constants.roles import Role
from src.shared.dependencies.db import get_db
from src.shared.dependencies.rbac import require_role
from src.shared.dependencies.redis import get_redis
from src.shared.schemas.pagination import PaginationParams
from src.shared.schemas.responses import MessageResponse, StorageUploadResponse

if TYPE_CHECKING:
    from pymongo.asynchronous.database import AsyncDatabase
    from redis.asyncio import Redis

router = APIRouter(
    prefix="/admin",
    tags=["admin"],
    dependencies=[Depends(require_role(Role.ADMIN))],
)


def _build_controller(
    db: Annotated["AsyncDatabase", Depends(get_db)],
    redis_client: Annotated["Redis", Depends(get_redis)],
) -> AdminController:
    auth_repo = AuthRepository(db)
    companies_repo = CompaniesRepository(db)
    users_repo = UsersRepository(db)
    auth_service = AuthService(
        repository=auth_repo,
        redis_client=redis_client,
        verification_repository=EmailVerificationRepository(db),
        companies_repository=companies_repo,
        users_repository=users_repo,
    )
    users_service = UsersService(users_repo, auth_repo)
    compliance_review = build_compliance_review_service(db, redis_client)
    companies_service = CompaniesService(
        companies_repo,
        auth_repo,
        compliance_review=compliance_review,
    )
    opportunities_repo = OpportunitiesRepository(db)
    opportunities_service = OpportunitiesService(
        opportunities_repo,
        auth_repo,
        companies_repo,
        build_billing_service(db),
    )
    service = AdminService(
        auth_repository=auth_repo,
        auth_service=auth_service,
        companies_repository=companies_repo,
        companies_service=companies_service,
        opportunities_repository=opportunities_repo,
        opportunities_service=opportunities_service,
        users_service=users_service,
        verification_repository=EmailVerificationRepository(db),
        compliance_review=compliance_review,
        dmc_admin=build_admin_service(db, redis_client),
    )
    return AdminController(service)


ControllerDep = Annotated[AdminController, Depends(_build_controller)]


def _build_agreements_controller(
    db: Annotated["AsyncDatabase", Depends(get_db)],
    redis_client: Annotated["Redis", Depends(get_redis)],
) -> AgreementsController:
    auth_repo = AuthRepository(db)
    notifications = AgreementNotificationService(
        auth_repo=auth_repo,
        user_notifications_repo=UserNotificationsRepository(db),
        email_sender=email_sender,
        notification_realtime=NotificationRealtimePublisher(redis_client),
    )
    service = AgreementsService(
        AgreementsRepository(db),
        AgreementEventsRepository(db),
        auth_repo,
        CompaniesRepository(db),
        UsersRepository(db),
        notifications=notifications,
        messages_repository=ConversationMessagesRepository(db),
        opportunities_repository=OpportunitiesRepository(db),
        platform_settings_repository=PlatformSettingsRepository(db),
        visual_signatures_service=build_visual_signatures_service(db),
    )
    return AgreementsController(service)


AgreementsControllerDep = Annotated[
    AgreementsController, Depends(_build_agreements_controller)
]


def _user_list_params(
    pagination: Annotated[PaginationParams, Depends(PaginationParams.as_query)],
    role: Role | None = Query(default=None),
    is_active: bool | None = Query(default=None),
    email: str | None = Query(default=None, max_length=254),
) -> AdminUserListParams:
    return AdminUserListParams(
        page=pagination.page,
        page_size=pagination.page_size,
        role=role,
        is_active=is_active,
        email=email,
    )


UserListParamsDep = Annotated[AdminUserListParams, Depends(_user_list_params)]


# --------------------------------------------------------------------- users
@router.get(
    "/users",
    response_model=AdminUserListResponse,
    summary="List all users.",
)
async def list_users(
    controller: ControllerDep, params: UserListParamsDep
) -> AdminUserListResponse:
    return await controller.list_users(params)


@router.get(
    "/users/{user_id}",
    response_model=AdminUserListItem,
    summary="Get a user by ID.",
)
async def get_user(controller: ControllerDep, user_id: UUID) -> AdminUserListItem:
    return await controller.get_user(user_id)


@router.get(
    "/users/{user_id}/profile",
    response_model=UserProfileResponse,
    summary="Get a user's extended profile.",
)
async def get_user_profile(
    controller: ControllerDep, user_id: UUID
) -> UserProfileResponse:
    return await controller.get_user_profile(user_id)


@router.post(
    "/users",
    response_model=RegisterResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a user with an arbitrary role.",
)
async def create_user(
    payload: AdminRegisterRequest,
    controller: ControllerDep,
    current_user: CurrentUserDep,
) -> RegisterResponse:
    return await controller.create_user(payload, actor_firebase_uid=current_user.uid)


@router.patch(
    "/users/{user_id}",
    response_model=MeResponse,
    summary="Update a user (role, status, profile).",
)
async def update_user(
    user_id: UUID,
    payload: AdminUserUpdate,
    controller: ControllerDep,
    current_user: CurrentUserDep,
) -> MeResponse:
    return await controller.update_user(
        user_id, payload, actor_firebase_uid=current_user.uid
    )


@router.delete(
    "/users/{user_id}",
    response_model=MessageResponse,
    summary="Delete a user and their profile.",
)
async def delete_user(
    controller: ControllerDep,
    user_id: UUID,
    current_user: CurrentUserDep,
) -> MessageResponse:
    await controller.delete_user(user_id, actor_firebase_uid=current_user.uid)
    return MessageResponse(message="User deleted successfully.")


# ----------------------------------------------------------------- companies
@router.get(
    "/companies",
    response_model=AdminCompanyListResponse,
    summary="List all companies.",
)
async def list_companies(
    controller: ControllerDep,
    pagination: Annotated[PaginationParams, Depends(PaginationParams.as_query)],
) -> AdminCompanyListResponse:
    return await controller.list_companies(
        page=pagination.page, page_size=pagination.page_size
    )


@router.get(
    "/companies/{company_id}",
    response_model=CompanyResponse,
    summary="Get a company by ID.",
)
async def get_company(
    controller: ControllerDep, company_id: UUID
) -> CompanyResponse:
    return await controller.get_company(company_id)


@router.post(
    "/companies",
    response_model=CompanyResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a company for a specific user.",
)
async def create_company(
    payload: AdminCompanyCreate, controller: ControllerDep
) -> CompanyResponse:
    return await controller.create_company(payload)


@router.patch(
    "/companies/{company_id}",
    response_model=CompanyResponse,
    summary="Update a company.",
)
async def update_company(
    company_id: UUID, payload: CompanyUpdate, controller: ControllerDep
) -> CompanyResponse:
    return await controller.update_company(company_id, payload)


@router.delete(
    "/companies/{company_id}",
    response_model=MessageResponse,
    summary="Soft-delete a company.",
)
async def delete_company(
    controller: ControllerDep, company_id: UUID
) -> MessageResponse:
    await controller.delete_company(company_id)
    return MessageResponse(message="Company deleted successfully.")


@router.post(
    "/companies/{company_id}/documents/{kind}/upload",
    response_model=CompanyResponse,
    summary="Upload or replace a company compliance document.",
)
async def upload_company_document(
    company_id: UUID,
    kind: str,
    controller: ControllerDep,
    file: UploadFile = File(...),
    approve: Annotated[bool, Query()] = True,
) -> CompanyResponse:
    return await controller.upload_company_document(
        company_id, kind, file, approve=approve
    )


@router.post(
    "/companies/{company_id}/documents/{kind}/approve",
    response_model=CompanyResponse,
    summary="Approve a company compliance document.",
)
async def approve_company_document(
    company_id: UUID,
    kind: str,
    controller: ControllerDep,
    current_user: CurrentUserDep,
) -> CompanyResponse:
    return await controller.approve_company_document(
        company_id, kind, firebase_uid=current_user.uid
    )


@router.post(
    "/companies/{company_id}/documents/{kind}/reject",
    response_model=CompanyResponse,
    summary="Reject a company compliance document with a reason.",
)
async def reject_company_document(
    company_id: UUID,
    kind: str,
    payload: CompanyDocumentReject,
    controller: ControllerDep,
    current_user: CurrentUserDep,
) -> CompanyResponse:
    return await controller.reject_company_document(
        company_id, kind, payload.reason, firebase_uid=current_user.uid
    )


# ------------------------------------------------------------- opportunities
@router.get(
    "/opportunities",
    response_model=OpportunityListResponse,
    summary="List all opportunities.",
)
async def list_opportunities(
    controller: ControllerDep,
    params: Annotated[OpportunityListParams, Depends(OpportunityListParams.as_query)],
) -> OpportunityListResponse:
    return await controller.list_opportunities(params)


@router.get(
    "/opportunities/{opportunity_id}",
    response_model=OpportunityResponse,
    summary="Get an opportunity by ID.",
)
async def get_opportunity(
    controller: ControllerDep, opportunity_id: UUID
) -> OpportunityResponse:
    return await controller.get_opportunity(opportunity_id)


@router.patch(
    "/opportunities/{opportunity_id}",
    response_model=OpportunityResponse,
    summary="Update an opportunity.",
)
async def update_opportunity(
    opportunity_id: UUID,
    payload: OpportunityUpdate,
    controller: ControllerDep,
) -> OpportunityResponse:
    return await controller.update_opportunity(opportunity_id, payload)


@router.delete(
    "/opportunities/{opportunity_id}",
    response_model=MessageResponse,
    summary="Soft-delete an opportunity.",
)
async def delete_opportunity(
    controller: ControllerDep, opportunity_id: UUID
) -> MessageResponse:
    await controller.delete_opportunity(opportunity_id)
    return MessageResponse(message="Opportunity deleted successfully.")


# --------------------------------------------------------------- agreements
@router.get(
    "/agreements",
    response_model=AgreementListResponse,
    summary="List all agreements (platform admin).",
)
async def admin_list_agreements(
    controller: AgreementsControllerDep,
    current_user: CurrentUserDep,
    params: Annotated[AgreementListParams, Depends(AgreementListParams.as_query)],
) -> AgreementListResponse:
    return await controller.list(params, current_user)


@router.get(
    "/agreements/{agreement_id}",
    response_model=AgreementResponse,
    summary="Get agreement detail (platform admin).",
)
async def admin_get_agreement(
    agreement_id: UUID,
    controller: AgreementsControllerDep,
    current_user: CurrentUserDep,
) -> AgreementResponse:
    return await controller.get(agreement_id, current_user)


@router.get(
    "/agreements/{agreement_id}/timeline",
    response_model=TimelineResponse,
    summary="Agreement timeline (platform admin).",
)
async def admin_agreement_timeline(
    agreement_id: UUID,
    controller: AgreementsControllerDep,
    current_user: CurrentUserDep,
) -> TimelineResponse:
    return await controller.timeline(agreement_id, current_user)


@router.get(
    "/agreements/{agreement_id}/progress",
    response_model=ProgressResponse,
    summary="Agreement progress (platform admin).",
)
async def admin_agreement_progress(
    agreement_id: UUID,
    controller: AgreementsControllerDep,
    current_user: CurrentUserDep,
) -> ProgressResponse:
    return await controller.progress(agreement_id, current_user)


@router.get(
    "/agreements/{agreement_id}/download/{artifact}",
    response_model=DownloadUrlResponse,
    summary="Download agreement artifact (platform admin).",
)
async def admin_download_agreement(
    agreement_id: UUID,
    artifact: str,
    controller: AgreementsControllerDep,
    current_user: CurrentUserDep,
    request: Request,
) -> DownloadUrlResponse:
    return await controller.download(agreement_id, artifact, current_user, request)


# ---------------------------------------------------------- notifications
def _build_notification_groups_controller(
    db: Annotated["AsyncDatabase", Depends(get_db)],
) -> AdminNotificationGroupsController:
    return build_admin_notification_groups_controller(db)


def _build_notification_campaigns_controller(
    db: Annotated["AsyncDatabase", Depends(get_db)],
    redis_client: Annotated["Redis", Depends(get_redis)],
) -> AdminNotificationCampaignsController:
    return build_admin_notification_campaigns_controller(db, redis_client)


NotificationGroupsControllerDep = Annotated[
    AdminNotificationGroupsController, Depends(_build_notification_groups_controller)
]
NotificationCampaignsControllerDep = Annotated[
    AdminNotificationCampaignsController,
    Depends(_build_notification_campaigns_controller),
]


async def _admin_user_id(
    db: Annotated["AsyncDatabase", Depends(get_db)],
    current_user: CurrentUserDep,
) -> UUID:
    auth_repo = AuthRepository(db)
    user = await auth_repo.get_by_firebase_uid(current_user.uid)
    if user is None:
        from src.core.exceptions import NotFoundError

        raise NotFoundError("User not found.")
    return user.id


AdminUserIdDep = Annotated[UUID, Depends(_admin_user_id)]


@router.get(
    "/notification-groups",
    response_model=NotificationGroupListResponse,
    summary="List notification groups.",
)
async def list_notification_groups(
    controller: NotificationGroupsControllerDep,
    pagination: Annotated[PaginationParams, Depends(PaginationParams.as_query)],
) -> NotificationGroupListResponse:
    return await controller.list(
        page=pagination.page, page_size=pagination.page_size
    )


@router.post(
    "/notification-groups",
    response_model=NotificationGroupResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a notification group.",
)
async def create_notification_group(
    payload: NotificationGroupCreate,
    controller: NotificationGroupsControllerDep,
    admin_id: AdminUserIdDep,
) -> NotificationGroupResponse:
    return await controller.create(payload, created_by=admin_id)


@router.get(
    "/notification-groups/{group_id}",
    response_model=NotificationGroupResponse,
    summary="Get a notification group.",
)
async def get_notification_group(
    group_id: UUID,
    controller: NotificationGroupsControllerDep,
) -> NotificationGroupResponse:
    return await controller.get(group_id)


@router.patch(
    "/notification-groups/{group_id}",
    response_model=NotificationGroupResponse,
    summary="Update a notification group.",
)
async def update_notification_group(
    group_id: UUID,
    payload: NotificationGroupUpdate,
    controller: NotificationGroupsControllerDep,
) -> NotificationGroupResponse:
    return await controller.update(group_id, payload)


@router.delete(
    "/notification-groups/{group_id}",
    response_model=MessageResponse,
    summary="Delete a notification group.",
)
async def delete_notification_group(
    group_id: UUID,
    controller: NotificationGroupsControllerDep,
) -> MessageResponse:
    await controller.delete(group_id)
    return MessageResponse(message="Notification group deleted successfully.")


# ------------------------------------------------------- contract sections
def _build_contract_sections_controller(
    db: Annotated["AsyncDatabase", Depends(get_db)],
) -> AdminContractSectionsController:
    return build_admin_contract_sections_controller(db)


ContractSectionsControllerDep = Annotated[
    AdminContractSectionsController, Depends(_build_contract_sections_controller)
]


@router.get(
    "/contract-sections",
    response_model=ContractSectionListResponse,
    summary="List contract section templates.",
)
async def list_contract_sections(
    controller: ContractSectionsControllerDep,
    pagination: Annotated[PaginationParams, Depends(PaginationParams.as_query)],
    contract_type: SectionAppliesTo | None = Query(default=None),
    opportunity_type: OpportunityType | None = Query(default=None),
    active_only: bool = Query(default=False),
) -> ContractSectionListResponse:
    return await controller.list(
        page=pagination.page,
        page_size=pagination.page_size,
        contract_type=contract_type,
        opportunity_type=opportunity_type,
        active_only=active_only,
    )


@router.get(
    "/contract-sections/structure",
    response_model=MinutaStructureResponse,
    summary="Get full minuta section structure (system + admin).",
)
async def get_contract_sections_structure(
    controller: ContractSectionsControllerDep,
    contract_type: SectionAppliesTo | None = Query(default=None),
    opportunity_type: OpportunityType | None = Query(default=None),
) -> MinutaStructureResponse:
    return await controller.get_structure(
        contract_type=contract_type,
        opportunity_type=opportunity_type,
    )


@router.get(
    "/contract-sections/preview",
    response_model=ContractPreviewResponse,
    summary="Preview the composed contract for an opportunity type.",
)
async def get_contract_sections_preview(
    controller: ContractSectionsControllerDep,
    opportunity_type: OpportunityType = Query(...),
) -> ContractPreviewResponse:
    return await controller.get_preview(opportunity_type=opportunity_type)


@router.put(
    "/contract-sections/reorder",
    response_model=ContractSectionListResponse,
    summary="Reorder admin-managed contract section templates.",
)
async def reorder_contract_sections(
    payload: ContractSectionReorder,
    controller: ContractSectionsControllerDep,
) -> ContractSectionListResponse:
    return await controller.reorder(payload)


@router.post(
    "/contract-sections",
    response_model=ContractSectionResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a contract section template.",
)
async def create_contract_section(
    payload: ContractSectionCreate,
    controller: ContractSectionsControllerDep,
    admin_id: AdminUserIdDep,
) -> ContractSectionResponse:
    return await controller.create(payload, created_by=admin_id)


@router.get(
    "/contract-sections/{section_id}",
    response_model=ContractSectionResponse,
    summary="Get a contract section template.",
)
async def get_contract_section(
    section_id: UUID,
    controller: ContractSectionsControllerDep,
) -> ContractSectionResponse:
    return await controller.get(section_id)


@router.patch(
    "/contract-sections/{section_id}",
    response_model=ContractSectionResponse,
    summary="Update a contract section template.",
)
async def update_contract_section(
    section_id: UUID,
    payload: ContractSectionUpdate,
    controller: ContractSectionsControllerDep,
) -> ContractSectionResponse:
    return await controller.update(section_id, payload)


@router.delete(
    "/contract-sections/{section_id}",
    response_model=MessageResponse,
    summary="Delete a contract section template.",
)
async def delete_contract_section(
    section_id: UUID,
    controller: ContractSectionsControllerDep,
) -> MessageResponse:
    await controller.delete(section_id)
    return MessageResponse(message="Contract section deleted successfully.")


# ------------------------------------------------------ contract proposals
def _build_contract_proposals_controller(
    db: Annotated["AsyncDatabase", Depends(get_db)],
    redis_client: Annotated["Redis", Depends(get_redis)],
) -> ContractProposalsController:
    return build_admin_contract_proposals_controller(db, redis_client)


ContractProposalsControllerDep = Annotated[
    ContractProposalsController, Depends(_build_contract_proposals_controller)
]


@router.get(
    "/contract-proposals",
    response_model=ContractProposalListResponse,
    summary="List all contract proposals (minutas).",
)
async def admin_list_contract_proposals(
    controller: ContractProposalsControllerDep,
    pagination: Annotated[PaginationParams, Depends(PaginationParams.as_query)],
    conversation_id: UUID | None = Query(default=None),
) -> ContractProposalListResponse:
    return await controller.admin_list(
        page=pagination.page,
        page_size=pagination.page_size,
        conversation_id=conversation_id,
    )


@router.get(
    "/contract-proposals/{proposal_id}",
    response_model=ContractProposalResponse,
    summary="Get a contract proposal (minuta).",
)
async def admin_get_contract_proposal(
    proposal_id: UUID,
    controller: ContractProposalsControllerDep,
) -> ContractProposalResponse:
    return await controller.admin_get(proposal_id)


@router.get(
    "/notifications",
    response_model=NotificationCampaignListResponse,
    summary="List notification campaigns.",
)
async def list_notification_campaigns(
    controller: NotificationCampaignsControllerDep,
    pagination: Annotated[PaginationParams, Depends(PaginationParams.as_query)],
) -> NotificationCampaignListResponse:
    return await controller.list(
        page=pagination.page, page_size=pagination.page_size
    )


@router.post(
    "/notifications",
    response_model=NotificationCampaignResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create and optionally send a notification campaign.",
)
async def create_notification_campaign(
    payload: NotificationCampaignCreate,
    controller: NotificationCampaignsControllerDep,
    current_user: CurrentUserDep,
) -> NotificationCampaignResponse:
    return await controller.create(payload, current_user)


@router.get(
    "/notifications/{campaign_id}",
    response_model=NotificationCampaignResponse,
    summary="Get a notification campaign.",
)
async def get_notification_campaign(
    campaign_id: UUID,
    controller: NotificationCampaignsControllerDep,
) -> NotificationCampaignResponse:
    return await controller.get(campaign_id)


@router.post(
    "/notifications/{campaign_id}/cancel",
    response_model=NotificationCampaignResponse,
    summary="Cancel a scheduled notification campaign.",
)
async def cancel_notification_campaign(
    campaign_id: UUID,
    controller: NotificationCampaignsControllerDep,
) -> NotificationCampaignResponse:
    return await controller.cancel(campaign_id)


@router.post(
    "/notifications/{campaign_id}/send-now",
    response_model=NotificationCampaignResponse,
    summary="Send a notification campaign immediately.",
)
async def send_notification_campaign_now(
    campaign_id: UUID,
    controller: NotificationCampaignsControllerDep,
) -> NotificationCampaignResponse:
    return await controller.send_now(campaign_id)


# ---------------------------------------------------------------------- blog
def _build_blog_controller(
    db: Annotated["AsyncDatabase", Depends(get_db)],
) -> AdminBlogController:
    return build_admin_blog_controller(db)


BlogControllerDep = Annotated[AdminBlogController, Depends(_build_blog_controller)]


@router.get(
    "/blog/posts",
    response_model=BlogPostListResponse,
    summary="List blog posts (admin).",
)
async def list_blog_posts(
    controller: BlogControllerDep,
    params: Annotated[BlogAdminListParams, Depends(BlogAdminListParams.as_query)],
) -> BlogPostListResponse:
    return await controller.list(params)


@router.post(
    "/blog/posts/images/upload",
    response_model=StorageUploadResponse,
    summary="Upload a blog cover image.",
)
async def upload_blog_cover(
    controller: BlogControllerDep,
    admin_id: AdminUserIdDep,
    file: UploadFile = File(...),
) -> StorageUploadResponse:
    return await controller.upload_cover(file, owner_id=admin_id)


@router.post(
    "/blog/posts/import-pdf",
    response_model=BlogPdfImportResponse,
    summary="Import a PDF as formatted blog content.",
)
async def import_blog_pdf(
    controller: BlogControllerDep,
    file: UploadFile = File(...),
) -> BlogPdfImportResponse:
    return await controller.import_pdf(file)


@router.get(
    "/blog/posts/{post_id}",
    response_model=BlogPostResponse,
    summary="Get a blog post (admin).",
)
async def get_blog_post(
    post_id: UUID,
    controller: BlogControllerDep,
) -> BlogPostResponse:
    return await controller.get(post_id)


@router.post(
    "/blog/posts",
    response_model=BlogPostResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a blog post.",
)
async def create_blog_post(
    payload: BlogPostCreate,
    controller: BlogControllerDep,
    admin_id: AdminUserIdDep,
) -> BlogPostResponse:
    return await controller.create(payload, created_by=admin_id)


@router.patch(
    "/blog/posts/{post_id}",
    response_model=BlogPostResponse,
    summary="Update a blog post.",
)
async def update_blog_post(
    post_id: UUID,
    payload: BlogPostUpdate,
    controller: BlogControllerDep,
) -> BlogPostResponse:
    return await controller.update(post_id, payload)


@router.delete(
    "/blog/posts/{post_id}",
    response_model=MessageResponse,
    summary="Delete a blog post.",
)
async def delete_blog_post(
    post_id: UUID,
    controller: BlogControllerDep,
) -> MessageResponse:
    return await controller.delete(post_id)


@router.post(
    "/blog/posts/{post_id}/publish",
    response_model=BlogPostResponse,
    summary="Publish a blog post immediately.",
)
async def publish_blog_post(
    post_id: UUID,
    controller: BlogControllerDep,
) -> BlogPostResponse:
    return await controller.publish(post_id)


@router.post(
    "/blog/posts/{post_id}/disable",
    response_model=BlogPostResponse,
    summary="Disable a blog post (410 on public slug).",
)
async def disable_blog_post(
    post_id: UUID,
    controller: BlogControllerDep,
) -> BlogPostResponse:
    return await controller.disable(post_id)


# ------------------------------------------------------------------ support
_SUPPORT_HEARTBEAT_SECONDS = 30


def _build_support_controller(
    db: Annotated["AsyncDatabase", Depends(get_db)],
    redis_client: Annotated["Redis", Depends(get_redis)],
) -> AdminSupportController:
    return build_admin_support_controller(db, redis_client)


SupportControllerDep = Annotated[
    AdminSupportController, Depends(_build_support_controller)
]


async def _support_ticket_event_stream(
    redis_client: Redis,
    ticket_id: UUID,
) -> AsyncIterator[str]:
    async for event in subscribe_support_ticket(redis_client, ticket_id):
        if event.get("type") == "ping":
            yield f"event: ping\ndata: {{}}\n\n"
            continue
        event_type = event.get("type", "message")
        yield f"event: {event_type}\ndata: {json.dumps(event.get('data', {}))}\n\n"


async def _support_admin_event_stream(
    redis_client: Redis,
    firebase_uid: str,
    auth_repo: AuthRepository,
    presence: PresenceService,
) -> AsyncIterator[str]:
    user = await auth_repo.get_by_firebase_uid(firebase_uid)
    if user is None:
        yield f"event: error\ndata: {json.dumps({'message': 'User not found'})}\n\n"
        return

    await presence.touch(user.id)
    async for event in subscribe_support_admin(redis_client):
        if event.get("type") == "ping":
            await presence.touch(user.id)
            yield f"event: ping\ndata: {{}}\n\n"
            continue
        event_type = event.get("type", "message")
        yield f"event: {event_type}\ndata: {json.dumps(event.get('data', {}))}\n\n"


@router.get(
    "/support/tickets",
    response_model=SupportTicketListResponse,
    summary="List all support tickets.",
)
async def list_support_tickets(
    controller: SupportControllerDep,
    params: Annotated[
        AdminSupportTicketListParams, Depends(AdminSupportTicketListParams.as_query)
    ],
) -> SupportTicketListResponse:
    return await controller.list_tickets(params)


@router.get(
    "/support/tickets/{ticket_id}",
    response_model=SupportTicketDetailResponse,
    summary="Get support ticket detail.",
)
async def get_support_ticket(
    ticket_id: UUID,
    controller: SupportControllerDep,
) -> SupportTicketDetailResponse:
    return await controller.get_ticket(ticket_id)


@router.get(
    "/support/tickets/{ticket_id}/messages",
    response_model=SupportMessageListResponse,
    summary="List all messages including internal notes.",
)
async def list_support_messages(
    ticket_id: UUID,
    controller: SupportControllerDep,
) -> SupportMessageListResponse:
    return await controller.list_messages(ticket_id)


@router.post(
    "/support/tickets/{ticket_id}/messages",
    response_model=SupportMessageResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Reply to the user.",
)
async def add_support_reply(
    ticket_id: UUID,
    payload: SupportMessageCreate,
    controller: SupportControllerDep,
    current_user: CurrentUserDep,
) -> SupportMessageResponse:
    return await controller.add_reply(ticket_id, payload, current_user)


@router.post(
    "/support/tickets/{ticket_id}/notes",
    response_model=SupportMessageResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Add an internal note (admins only).",
)
async def add_support_note(
    ticket_id: UUID,
    payload: SupportInternalNoteCreate,
    controller: SupportControllerDep,
    current_user: CurrentUserDep,
) -> SupportMessageResponse:
    return await controller.add_note(ticket_id, payload, current_user)


@router.patch(
    "/support/tickets/{ticket_id}/assign",
    response_model=SupportTicketResponse,
    summary="Assign ticket to an admin.",
)
async def assign_support_ticket(
    ticket_id: UUID,
    payload: SupportTicketAssign,
    controller: SupportControllerDep,
    current_user: CurrentUserDep,
) -> SupportTicketResponse:
    return await controller.assign(ticket_id, payload, current_user)


@router.patch(
    "/support/tickets/{ticket_id}/close",
    response_model=SupportTicketResponse,
    summary="Close a support ticket.",
)
async def close_support_ticket(
    ticket_id: UUID,
    controller: SupportControllerDep,
    current_user: CurrentUserDep,
) -> SupportTicketResponse:
    return await controller.close(ticket_id, current_user)


@router.patch(
    "/support/tickets/{ticket_id}/reopen",
    response_model=SupportTicketResponse,
    summary="Reopen a closed support ticket.",
)
async def reopen_support_ticket(
    ticket_id: UUID,
    controller: SupportControllerDep,
    current_user: CurrentUserDep,
) -> SupportTicketResponse:
    return await controller.reopen(ticket_id, current_user)


@router.post(
    "/support/tickets/{ticket_id}/messages/read",
    response_model=SupportMessageListResponse,
    summary="Mark user messages as read by admin.",
)
async def mark_support_messages_read_admin(
    ticket_id: UUID,
    controller: SupportControllerDep,
) -> SupportMessageListResponse:
    return await controller.mark_messages_read(ticket_id)


@router.get(
    "/support/tickets/{ticket_id}/stream",
    summary="SSE stream of real-time events for a specific ticket.",
    status_code=status.HTTP_200_OK,
)
async def support_admin_ticket_stream(
    ticket_id: UUID,
    controller: SupportControllerDep,
    redis_client: Annotated["Redis", Depends(get_redis)],
) -> StreamingResponse:
    await controller.get_ticket(ticket_id)

    async def _stream_with_heartbeat() -> AsyncIterator[str]:
        queue: asyncio.Queue[str | None] = asyncio.Queue()

        async def _producer() -> None:
            try:
                async for chunk in _support_ticket_event_stream(redis_client, ticket_id):
                    await queue.put(chunk)
            except asyncio.CancelledError:
                await queue.put(None)
                raise
            except Exception:  # noqa: BLE001
                await queue.put(None)

        producer_task = asyncio.create_task(_producer())
        try:
            while True:
                try:
                    chunk = await asyncio.wait_for(
                        queue.get(), timeout=_SUPPORT_HEARTBEAT_SECONDS
                    )
                except TimeoutError:
                    yield f"event: ping\ndata: {{}}\n\n"
                    continue
                if chunk is None:
                    break
                yield chunk
        finally:
            producer_task.cancel()
            with suppress(asyncio.CancelledError):
                await producer_task

    return StreamingResponse(
        _stream_with_heartbeat(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get(
    "/support/stream",
    summary="SSE stream of support events for admins.",
    status_code=status.HTTP_200_OK,
)
async def support_admin_stream(
    current_user: CurrentUserDep,
    db: Annotated["AsyncDatabase", Depends(get_db)],
    redis_client: Annotated["Redis", Depends(get_redis)],
) -> StreamingResponse:
    auth_repo = AuthRepository(db)
    support_service = build_support_service(db, redis_client)

    async def _stream_with_heartbeat() -> AsyncIterator[str]:
        queue: asyncio.Queue[str | None] = asyncio.Queue()
        await support_service.touch_presence(firebase_uid=current_user.uid)

        async def _producer() -> None:
            try:
                async for chunk in _support_admin_event_stream(
                    redis_client,
                    current_user.uid,
                    auth_repo,
                    PresenceService(redis_client),
                ):
                    await queue.put(chunk)
            except asyncio.CancelledError:
                await queue.put(None)
                raise
            except Exception:  # noqa: BLE001
                await queue.put(None)

        producer_task = asyncio.create_task(_producer())
        try:
            while True:
                try:
                    chunk = await asyncio.wait_for(
                        queue.get(), timeout=_SUPPORT_HEARTBEAT_SECONDS
                    )
                except TimeoutError:
                    await support_service.touch_presence(firebase_uid=current_user.uid)
                    yield f"event: ping\ndata: {{}}\n\n"
                    continue
                if chunk is None:
                    break
                yield chunk
        finally:
            producer_task.cancel()
            with suppress(asyncio.CancelledError):
                await producer_task

    return StreamingResponse(
        _stream_with_heartbeat(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


# ----------------------------------------------------------- conversations
_CONVERSATION_HEARTBEAT_SECONDS = 30


def _build_conversations_controller(
    db: Annotated["AsyncDatabase", Depends(get_db)],
    redis_client: Annotated["Redis", Depends(get_redis)],
) -> AdminConversationsController:
    return build_admin_conversations_controller(db, redis_client)


ConversationsControllerDep = Annotated[
    AdminConversationsController, Depends(_build_conversations_controller)
]


async def _conversation_thread_event_stream(
    redis_client: Redis,
    conversation_id: UUID,
) -> AsyncIterator[str]:
    async for event in subscribe_conversation_thread(redis_client, conversation_id):
        if event.get("type") == "ping":
            yield "event: ping\ndata: {}\n\n"
            continue
        event_type = event.get("type", "message")
        yield f"event: {event_type}\ndata: {json.dumps(event.get('data', {}))}\n\n"


async def _conversation_admin_event_stream(
    redis_client: Redis,
    firebase_uid: str,
    auth_repo: AuthRepository,
    presence: PresenceService,
) -> AsyncIterator[str]:
    user = await auth_repo.get_by_firebase_uid(firebase_uid)
    if user is None:
        yield f"event: error\ndata: {json.dumps({'message': 'User not found'})}\n\n"
        return

    await presence.touch(user.id)
    async for event in subscribe_conversation_admin(redis_client):
        if event.get("type") == "ping":
            await presence.touch(user.id)
            yield "event: ping\ndata: {}\n\n"
            continue
        event_type = event.get("type", "message")
        yield f"event: {event_type}\ndata: {json.dumps(event.get('data', {}))}\n\n"


@router.get(
    "/conversations",
    response_model=ConversationListResponse,
    summary="List all opportunity conversations.",
)
async def list_conversations_admin(
    controller: ConversationsControllerDep,
    params: Annotated[
        AdminConversationListParams, Depends(AdminConversationListParams.as_query)
    ],
) -> ConversationListResponse:
    return await controller.list_conversations(params)


@router.get(
    "/conversations/stream",
    summary="SSE stream of conversation events for admins.",
    status_code=status.HTTP_200_OK,
)
async def conversations_admin_stream(
    current_user: CurrentUserDep,
    db: Annotated["AsyncDatabase", Depends(get_db)],
    redis_client: Annotated["Redis", Depends(get_redis)],
) -> StreamingResponse:
    auth_repo = AuthRepository(db)
    presence = PresenceService(redis_client)

    async def _stream_with_heartbeat() -> AsyncIterator[str]:
        queue: asyncio.Queue[str | None] = asyncio.Queue()
        user = await auth_repo.get_by_firebase_uid(current_user.uid)
        if user is not None:
            await presence.touch(user.id)

        async def _producer() -> None:
            try:
                async for chunk in _conversation_admin_event_stream(
                    redis_client,
                    current_user.uid,
                    auth_repo,
                    presence,
                ):
                    await queue.put(chunk)
            except asyncio.CancelledError:
                await queue.put(None)
                raise
            except Exception:  # noqa: BLE001
                await queue.put(None)

        producer_task = asyncio.create_task(_producer())
        try:
            while True:
                try:
                    chunk = await asyncio.wait_for(
                        queue.get(), timeout=_CONVERSATION_HEARTBEAT_SECONDS
                    )
                except TimeoutError:
                    if user is not None:
                        await presence.touch(user.id)
                    yield "event: ping\ndata: {}\n\n"
                    continue
                if chunk is None:
                    break
                yield chunk
        finally:
            producer_task.cancel()
            with suppress(asyncio.CancelledError):
                await producer_task

    return StreamingResponse(
        _stream_with_heartbeat(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get(
    "/conversations/{conversation_id}",
    response_model=ConversationDetailResponse,
    summary="Get conversation detail.",
)
async def get_conversation_admin(
    conversation_id: UUID,
    controller: ConversationsControllerDep,
) -> ConversationDetailResponse:
    return await controller.get_conversation(conversation_id)


@router.get(
    "/conversations/{conversation_id}/messages",
    response_model=ConversationMessageListResponse,
    summary="List all messages including internal notes.",
)
async def list_conversation_messages_admin(
    conversation_id: UUID,
    controller: ConversationsControllerDep,
) -> ConversationMessageListResponse:
    return await controller.list_messages(conversation_id)


@router.post(
    "/conversations/{conversation_id}/notes",
    response_model=ConversationMessageResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Add an internal note (admins only).",
)
async def add_conversation_note(
    conversation_id: UUID,
    payload: ConversationInternalNoteCreate,
    controller: ConversationsControllerDep,
    current_user: CurrentUserDep,
) -> ConversationMessageResponse:
    return await controller.add_note(conversation_id, payload, current_user)


@router.get(
    "/conversations/{conversation_id}/stream",
    summary="SSE stream of real-time events for a specific conversation.",
    status_code=status.HTTP_200_OK,
)
async def conversation_admin_thread_stream(
    conversation_id: UUID,
    controller: ConversationsControllerDep,
    redis_client: Annotated["Redis", Depends(get_redis)],
) -> StreamingResponse:
    await controller.get_conversation(conversation_id)

    async def _stream_with_heartbeat() -> AsyncIterator[str]:
        queue: asyncio.Queue[str | None] = asyncio.Queue()

        async def _producer() -> None:
            try:
                async for chunk in _conversation_thread_event_stream(
                    redis_client, conversation_id
                ):
                    await queue.put(chunk)
            except asyncio.CancelledError:
                await queue.put(None)
                raise
            except Exception:  # noqa: BLE001
                await queue.put(None)

        producer_task = asyncio.create_task(_producer())
        try:
            while True:
                try:
                    chunk = await asyncio.wait_for(
                        queue.get(), timeout=_CONVERSATION_HEARTBEAT_SECONDS
                    )
                except TimeoutError:
                    yield "event: ping\ndata: {}\n\n"
                    continue
                if chunk is None:
                    break
                yield chunk
        finally:
            producer_task.cancel()
            with suppress(asyncio.CancelledError):
                await producer_task

    return StreamingResponse(
        _stream_with_heartbeat(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


__all__ = ["router"]

"""
Domain exceptions raised by the services.

The base class decides what the client gets when nothing catches the
exception, so pick it deliberately:

- NotFound, BadRequest, Forbidden, Unauthorized, ServiceUnavailable are
  werkzeug HTTP exceptions: Flask turns them into 404, 400, 403, 401 and
  503 on its own, no handling needed in the resource.
- Exception yields a 500. Those are the ones a resource *must* catch to
  answer anything else, which several of them do (WrongDateFormatException
  is caught for a 400, MalformedFileTreeException for a 400 too).
- Some Exception subclasses have an app-wide handler in
  register_error_handlers (zou/app/__init__.py): WrongParameterException,
  WrongIdFormatException, ModelWithRelationsDeletionException and
  WrongTaskTypeForEntityException give a 400,
  TwoFactorAuthenticationRequiredException a 403, and
  PreviewProcessingFailedException a 500 that shows its message and dict.

So a new exception inheriting Exception is a 500 until a route or
register_error_handlers handles it.
"""

from werkzeug.exceptions import (
    BadRequest,
    Forbidden,
    NotFound,
    ServiceUnavailable,
    Unauthorized,
)


class EpisodeNotFoundException(NotFound):
    pass


class SequenceNotFoundException(NotFound):
    pass


class ShotNotFoundException(NotFound):
    pass


class ConceptNotFoundException(NotFound):
    pass


class ConceptFolderNotFoundException(NotFound):
    pass


class SceneNotFoundException(NotFound):
    pass


class AssetNotFoundException(NotFound):
    pass


class AssetInstanceNotFoundException(NotFound):
    pass


class AssetTypeNotFoundException(NotFound):
    pass


class AttachmentFileNotFoundException(NotFound):
    pass


class TaskNotFoundException(NotFound):
    pass


class PreviewBackgroundFileNotFoundException(NotFound):
    pass


class DepartmentNotFoundException(NotFound):
    pass


class StudioNotFoundException(NotFound):
    pass


class TaskStatusNotFoundException(NotFound):
    pass


class TaskTypeNotFoundException(NotFound):
    pass


class PersonInProtectedAccounts(Forbidden):
    pass


class PersonNotFoundException(NotFound):
    pass


class SSOIdentityMismatchException(Forbidden):
    pass


class TimeSpentNotFoundException(NotFound):
    pass


class ProjectNotFoundException(NotFound):
    pass


class ProjectTemplateNotFoundException(NotFound):
    pass


class WorkingFileNotFoundException(NotFound):
    pass


class OutputFileNotFoundException(NotFound):
    pass


class SoftwareNotFoundException(NotFound):
    pass


class HardwareItemNotFoundException(NotFound):
    pass


class OutputTypeNotFoundException(NotFound):
    pass


class JobQueueDisabledException(Exception):
    """
    Raised when work that only a background worker can do is asked for
    while the job queue is disabled.
    """


class PreviewFileNotFoundException(NotFound):
    pass


class PreviewFileReuploadNotAllowedException(BadRequest):
    pass


class AnnotationLockTimeoutException(ServiceUnavailable):
    pass


class AnnotationNotFoundException(BadRequest):
    pass


class RevisionAlreadyExistsException(BadRequest):
    pass


class TooManyPreviewFilesException(BadRequest):
    pass


class CommentNotFoundException(NotFound):
    pass


class ChatNotFoundException(NotFound):
    pass


class OrganisationNotFoundException(NotFound):
    pass


class ReplyNotFoundException(NotFound):
    pass


class NewsNotFoundException(NotFound):
    pass


class EntityNotFoundException(NotFound):
    pass


class EntityLinkNotFoundException(NotFound):
    pass


class EntityTypeNotFoundException(NotFound):
    pass


class BuildJobNotFoundException(NotFound):
    pass


class PlaylistNotFoundException(NotFound):
    pass


class PlaylistLockTimeoutException(ServiceUnavailable):
    pass


class PlaylistShareLinkNotFoundException(NotFound):
    pass


class SearchFilterNotFoundException(NotFound):
    pass


class SearchFilterGroupNotFoundException(NotFound):
    pass


class NotificationNotFoundException(NotFound):
    pass


class SubscriptionNotFoundException(NotFound):
    pass


class MetadataDescriptorNotFoundException(NotFound):
    pass


class BudgetNotFoundException(NotFound):
    pass


class BudgetEntryNotFoundException(NotFound):
    pass


class MalformedFileTreeException(Exception):
    pass


class WrongFileTreeFileException(Exception):
    pass


class WrongPathFormatException(Exception):
    pass


class NoOutputFileException(Exception):
    pass


class NoAuthStrategyConfigured(Exception):
    pass


class WrongUserException(Exception):
    pass


class WrongPasswordException(Exception):
    pass


class MissingOTPException(Exception):
    def __init__(
        self,
        preferred_two_factor_authentication,
        two_factor_authentication_enabled,
    ):
        self.preferred_two_factor_authentication = (
            preferred_two_factor_authentication
        )
        self.two_factor_authentication_enabled = (
            two_factor_authentication_enabled
        )


class WrongOTPException(Exception):
    pass


class WrongExistingOTPException(Exception):
    pass


class TOTPAlreadyEnabledException(Exception):
    pass


class TOTPNotEnabledException(Exception):
    pass


class TwoFactorAuthenticationNotEnabledException(Exception):
    pass


class FIDONoPreregistrationException(Exception):
    pass


class FIDOServerException(Exception):
    pass


class FIDONotEnabledException(Exception):
    pass


class FIDODeviceNotFoundException(Exception):
    pass


class EmailOTPAlreadyEnabledException(Exception):
    pass


class EmailOTPNotEnabledException(Exception):
    pass


class NoTwoFactorAuthenticationEnabled(Exception):
    pass


class TwoFactorAuthenticationRequiredException(Exception):
    """
    Exception raised when 2FA is enforced but user has not set it up.
    """


class TooManyLoginFailedAttempts(Exception):
    pass


class UserCantConnectDueToNoFallback(Exception):
    pass


class InactiveUserException(Unauthorized):
    pass


class WrongDateFormatException(Exception):
    pass


class EntryAlreadyExistsException(Exception):
    pass


class PreviewAccountsUnavailableException(BadRequest):
    pass


class PreviewAccountNotFoundException(NotFound):
    pass


class WrongParameterException(Exception):
    def __init__(self, message, dict=None):
        super().__init__(message)
        self.dict = dict


class PreviewProcessingFailedException(Exception):
    """
    Raised when a preview file could not be processed server-side
    (e.g. ffmpeg normalization or file storage failure). This is an
    internal failure, not a client error. The app handler sends the
    message and the dict to the client with a 500.
    """

    def __init__(self, message, dict=None):
        super().__init__(message)
        self.dict = dict


class WrongIdFormatException(Exception):
    pass


class ModelWithRelationsDeletionException(Exception):
    pass


class EditNotFoundException(NotFound):
    pass


class StatusAutomationNotFoundException(NotFound):
    pass


class WrongTaskTypeForEntityException(Exception):
    pass


class IsUserLimitReachedException(Exception):
    pass


class ProductionScheduleVersionNotFoundException(NotFound):
    pass


class BackupFailedException(Exception):
    pass


class LdapGroupNotFoundException(Exception):
    pass


class LdapAmbiguousUserException(Exception):
    pass


class LdapAccountConflictException(Exception):
    pass


# Former misspelled names, kept so plugins written against them still import.
TooMuchLoginFailedAttemps = TooManyLoginFailedAttempts
UnactiveUserException = InactiveUserException

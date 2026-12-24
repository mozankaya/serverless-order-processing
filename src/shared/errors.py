"""Exceptions raised by the Lambda functions.

Step Functions matches Retry and Catch rules against these class names.
"""


class TransientDatabaseError(Exception):
    """A temporary DynamoDB problem. The same call can be retried."""


class OrderStateError(Exception):
    """The order is not in a state that allows the requested operation."""


class TemporaryPaymentError(Exception):
    """The payment failed for a temporary reason and can be retried."""


class PermanentPaymentError(Exception):
    """The payment was declined. Retrying does not change the result."""


class SimulatedConfirmationError(Exception):
    """Requested by the order file to demonstrate a failure after payment."""


class NotificationError(Exception):
    """The customer notification could not be sent."""

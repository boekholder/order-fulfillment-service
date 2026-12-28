from order_fulfillment.domain.common.errors import InvalidInputError


class InvalidReportRequestError(InvalidInputError):
    code = "invalid_report_request"

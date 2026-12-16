import csv
from io import StringIO

from flask import Response, current_app, make_response, stream_with_context
from slugify import slugify

FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def escape_formulas(row):
    """
    Return the given row with an apostrophe before each text that a
    spreadsheet would run as a formula.
    """
    return [
        (
            f"'{cell}"
            if isinstance(cell, str) and cell.startswith(FORMULA_PREFIXES)
            else cell
        )
        for cell in row
    ]


def unescape_formula(cell):
    """
    Remove the apostrophe that escape_formulas added, so that an exported
    file can be imported again.
    """
    if (
        isinstance(cell, str)
        and cell.startswith("'")
        and cell[1:].startswith(FORMULA_PREFIXES)
    ):
        return cell[1:]
    return cell


def build_csv_response(csv_content, file_name="export"):
    """
    Make a Flask response that returns the content of a CSV file.
    """
    file_name = build_csv_file_name(file_name)
    response_body = build_csv_string(csv_content)
    csv_response = make_response(response_body)
    csv_response = build_csv_headers(csv_response, file_name)

    return csv_response


def build_csv_stream_response(row_generator, file_name="export"):
    """
    Make a streaming Flask response from a row generator. Write and
    flush each row immediately, so that the full CSV does not stay in a
    memory buffer.
    """
    file_name = build_csv_file_name(file_name)

    def generate():
        try:
            for row in row_generator:
                buf = StringIO()
                csv.writer(buf, delimiter=";").writerow(escape_formulas(row))
                yield buf.getvalue()
        except Exception:
            # The status is sent: the client only sees a cut file.
            current_app.logger.error(
                f"CSV export {file_name} stopped before its end", exc_info=1
            )
            raise

    response = Response(
        stream_with_context(generate()),
        mimetype="text/csv",
    )
    response.headers["Content-Disposition"] = (
        f"attachment; filename={file_name}.csv"
    )
    return response


def build_csv_file_name(file_name):
    """
    Add the application name as a prefix of the file name.
    """
    return f"kitsu_{slugify(file_name, separator='_')}"


def build_csv_string(csv_content):
    """
    Build a CSV formatted string from an array.
    """
    string_wrapper = StringIO()
    csv_writer = csv.writer(string_wrapper, delimiter=";")
    csv_writer.writerows(escape_formulas(row) for row in csv_content)
    return string_wrapper.getvalue()


def build_csv_headers(csv_response, file_name):
    """
    Build the HTTP response headers that are necessary to return CSV
    content as a file.
    """
    csv_response.headers["Content-Disposition"] = (
        f"attachment; filename={file_name}.csv"
    )
    csv_response.headers["Content-type"] = "text/csv"
    return csv_response

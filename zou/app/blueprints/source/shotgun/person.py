from flask import current_app
from flask_jwt_extended import jwt_required

from zou.app import config, db
from zou.app.blueprints.source.shotgun.base import (
    BaseImportShotgunResource,
    ImportRemoveShotgunBaseResource,
)
from zou.app.blueprints.source.shotgun.exception import (
    ShotgunEntryImportFailed,
)
from zou.app.exceptions import PersonInProtectedAccounts
from zou.app.models.department import Department
from zou.app.models.person import DepartmentLink, Person
from zou.app.services import (
    departments_service,
)
from zou.app.utils.openapi import load_specs, swag_from

SPECS = load_specs(__file__, "openapi.yml")


class ImportShotgunPersonsResource(BaseImportShotgunResource):
    def __init__(self):
        BaseImportShotgunResource.__init__(self)

    @jwt_required()
    @swag_from(SPECS["ImportShotgunPersonsResource_post"])
    def post(self):
        """
        Import shotgun persons
        """
        return super().post()

    def extract_data(self, sg_person):
        is_active = sg_person.get("sg_status_list", "act") == "act"
        role = "user"

        rule_set = sg_person.get("permission_rule_set") or {}
        permission_group = rule_set.get("name", "")
        if permission_group == "Manager":
            role = "manager"
        elif permission_group == "Admin":
            role = "admin"

        if sg_person.get("department", None) is not None:
            department = departments_service.get_or_create_department(
                sg_person["department"]["name"]
            )
        else:
            department = None

        return {
            "first_name": sg_person["firstname"],
            "last_name": sg_person["lastname"],
            "email": sg_person["email"],
            "shotgun_id": sg_person["id"],
            "desktop_login": sg_person["login"],
            "active": is_active,
            "role": role,
            "department": department,
        }

    def import_entry(self, data):
        # Remove the department from the data. The import creates the link
        # to the department with the DepartmentLink table.
        imported_department = data.pop("department")

        if data["email"] != "changeme@email.com":
            person = Person.get_by(shotgun_id=data["shotgun_id"])
            if person is None:
                person = Person.get_by(email=data["email"], is_bot=False)
                if person is not None:
                    person.update({"shotgun_id": data["shotgun_id"]})

            if person is None:
                data["password"] = None
                person = Person.create(**data)
                current_app.logger.info(f"Person created: {person}")
            # If necessary, create or update the link between the department
            # and the person.
            if imported_department:
                department_person_link = (
                    db.session.query(DepartmentLink)
                    .filter_by(person_id=person.id)
                    .first()
                )
                department = Department.get_by(id=imported_department["id"])

                if department_person_link is None:
                    person.departments.append(department)
                    current_app.logger.info(
                        f"Department Person Link created: {department.name}-{person.full_name}"
                    )
                elif person.departments != [
                    department,
                ]:
                    person.departments = [
                        department,
                    ]
                    current_app.logger.info(
                        f"Department Person Link updated: {department.name}-{person.full_name}"
                    )

                person.save()

            return person

        else:
            raise ShotgunEntryImportFailed("This entry is not a real person.")


class ImportRemoveShotgunPersonResource(ImportRemoveShotgunBaseResource):
    def __init__(self):
        ImportRemoveShotgunBaseResource.__init__(
            self, Person, self.delete_func
        )

    @jwt_required()
    @swag_from(SPECS["ImportRemoveShotgunPersonResource_post"])
    def post(self):
        """
        Remove shotgun person
        """
        return super().post()

    def delete_func(self, person):
        if person.email in config.PROTECTED_ACCOUNTS:
            raise PersonInProtectedAccounts(
                "Can't delete this person it's a protected account."
            )
        person.delete()

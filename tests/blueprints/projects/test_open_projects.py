from tests.base import ApiDBTestCase
from zou.app.services import (
    metadata_descriptors_service,
    projects_service,
)


class OpenProjectRouteTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()

        self.project_id = str(self.generate_fixture_project().id)

    def test_open_projects(self):
        projects = self.get("data/projects/open/")

        self.assertEqual(len(projects), 1)
        self.assertEqual(projects[0]["name"], self.project.name)

    def a_tv_show_with(self, episodes):
        """
        A tv show carrying given (name, status) episodes. Returns them by
        name, since generate_fixture_episode repoints self.episode.
        """
        self.project.update({"production_type": "tvshow"})
        built = {}
        for name, status in episodes:
            episode = self.generate_fixture_episode(name)
            episode.update({"status": status})
            built[name] = episode
        return built

    def first_episode_id(self):
        return self.get("data/projects/open/")[0]["first_episode_id"]

    def test_the_first_episode_is_the_running_one_sorting_first(self):
        episodes = self.a_tv_show_with(
            [("E02", "running"), ("E01", "running")]
        )

        self.assertEqual(self.first_episode_id(), str(episodes["E01"].id))

    def test_a_running_episode_wins_over_a_finished_one_sorting_first(self):
        episodes = self.a_tv_show_with(
            [("E01", "complete"), ("E02", "running")]
        )

        self.assertEqual(self.first_episode_id(), str(episodes["E02"].id))

    def test_a_show_with_nothing_running_falls_back_to_its_episodes(self):
        episodes = self.a_tv_show_with(
            [("E02", "complete"), ("E01", "complete")]
        )
        # An asset sorting before every episode: the fallback is still about
        # episodes.
        self.generate_fixture_asset_type()
        self.generate_fixture_asset("Aardvark")

        self.assertEqual(self.first_episode_id(), str(episodes["E01"].id))

    def add_descriptors(self, project_id):
        """
        Give the project a descriptor kept to the studio and one published
        to clients. Returns the published one.
        """
        metadata_descriptors_service.add_metadata_descriptor(
            project_id, "Asset", "Contractor", "string", [], False
        )
        return metadata_descriptors_service.add_metadata_descriptor(
            project_id, "Asset", "Delivery", "string", [], True
        )

    def descriptor_ids(self, project):
        return [descriptor["id"] for descriptor in project["descriptors"]]

    def test_the_descriptors_follow_the_role_held_on_each_project(self):
        # A listing resolves no project, so its descriptors were narrowed on
        # the global role: a manager who is a client on a production read
        # the ones kept to the studio.
        client_project_id = self.project_id
        managed_project_id = str(self.generate_fixture_project("Agent 327").id)
        published = self.add_descriptors(client_project_id)
        self.add_descriptors(managed_project_id)
        manager_id = self.generate_fixture_user_manager()["id"]
        projects_service.add_team_member(
            client_project_id, manager_id, role="client"
        )
        projects_service.add_team_member(managed_project_id, manager_id)
        self.log_in_manager()

        projects = {
            project["id"]: project
            for project in self.get("data/projects/open")
        }

        self.assertEqual(
            self.descriptor_ids(projects[client_project_id]),
            [published["id"]],
        )
        self.assertEqual(len(projects[managed_project_id]["descriptors"]), 2)
        # A read by its id serves the same descriptors.
        self.assertEqual(
            self.get(f"data/projects/{client_project_id}")["descriptors"],
            projects[client_project_id]["descriptors"],
        )

    def test_a_client_promoted_on_a_project_lists_every_descriptor(self):
        self.add_descriptors(self.project_id)
        client_id = self.generate_fixture_user_client()["id"]
        projects_service.add_team_member(
            self.project_id, client_id, role="user"
        )
        self.log_in_client()

        projects = self.get("data/projects/open")

        self.assertEqual(len(projects[0]["descriptors"]), 2)

    def test_a_demoted_vendor_lists_their_departments_descriptors(self):
        # The manager belongs to no department: as a vendor on the project,
        # only the descriptors limited to no department are theirs.
        self.generate_fixture_department()
        shared = metadata_descriptors_service.add_metadata_descriptor(
            self.project_id, "Asset", "Contractor", "string", [], False
        )
        metadata_descriptors_service.add_metadata_descriptor(
            self.project_id,
            "Asset",
            "Rig",
            "string",
            [],
            False,
            [str(self.department.id)],
        )
        manager_id = self.generate_fixture_user_manager()["id"]
        projects_service.add_team_member(
            self.project_id, manager_id, role="vendor"
        )
        self.log_in_manager()

        projects = self.get("data/projects/open")

        self.assertEqual(self.descriptor_ids(projects[0]), [shared["id"]])

    def test_get_team(self):
        """
        An admin reads the team with each member's departments and
        per-project role embedded.
        """
        person = self.generate_fixture_person()
        self.generate_fixture_department()
        person.departments.append(self.department)
        person.save()
        projects_service.add_team_member(self.project_id, str(person.id))

        team = self.get(f"data/projects/{self.project_id}/team")

        self.assertEqual(len(team), 1)
        member = team[0]
        self.assertEqual(member["id"], str(person.id))
        self.assertEqual(member["departments"], [str(self.department.id)])
        self.assertIsNone(member["project_role"])
        self.assertNotIn("password", member)

    def add_member_with_private_fields(self):
        person = self.generate_fixture_person()
        person.update({"daily_salary": 320, "phone": "0600000000"})
        projects_service.add_team_member(self.project_id, str(person.id))
        return person

    def get_member(self, person):
        team = self.get(f"data/projects/{self.project_id}/team")
        return next(m for m in team if m["id"] == str(person.id))

    def assert_reads_emails_only(self, person):
        """
        Of the fields that an artist does not get, only the email is there.
        """
        member = self.get_member(person)
        self.assertEqual(
            set(member),
            set(person.present_minimal()) | {"email", "project_role"},
        )
        self.assertEqual(member["email"], person.email)
        self.assertEqual(member["departments"], [str(self.department.id)])

    def test_an_admin_reads_the_team_with_the_private_fields(self):
        person = self.add_member_with_private_fields()

        member = self.get_member(person)

        self.assertEqual(member["email"], person.email)
        self.assertEqual(member["phone"], "0600000000")
        self.assertEqual(member["daily_salary"], 320)
        self.assertEqual(member["contract_type"], "open-ended")

    def test_a_manager_reads_only_the_emails_of_the_team(self):
        person = self.add_member_with_private_fields()
        self.generate_fixture_department()
        person.set_departments([self.department.id])
        self.generate_fixture_user_manager()
        projects_service.add_team_member(
            self.project_id, self.user_manager["id"]
        )
        self.log_in_manager()

        self.assert_reads_emails_only(person)

    def test_a_production_manager_reads_only_the_emails_of_the_team(self):
        person = self.add_member_with_private_fields()
        self.generate_fixture_department()
        person.set_departments([self.department.id])
        artist = self.generate_fixture_user_cg_artist()
        projects_service.add_team_member(
            self.project_id, artist["id"], role="manager"
        )
        self.log_in_cg_artist()

        self.assert_reads_emails_only(person)

    def test_a_manager_supervising_the_project_reads_no_email(self):
        person = self.add_member_with_private_fields()
        self.generate_fixture_user_manager()
        projects_service.add_team_member(
            self.project_id, self.user_manager["id"], role="supervisor"
        )
        self.log_in_manager()

        member = self.get_member(person)

        self.assertEqual(
            set(member), set(person.present_minimal()) | {"project_role"}
        )

    def test_an_artist_reads_the_team_without_the_private_fields(self):
        person = self.generate_fixture_person()
        projects_service.add_team_member(self.project_id, str(person.id))
        artist = self.generate_fixture_user_cg_artist()
        projects_service.add_team_member(self.project_id, artist["id"])
        self.log_in_cg_artist()

        team = self.get(f"data/projects/{self.project_id}/team")

        member = next(m for m in team if m["id"] == str(person.id))
        self.assertEqual(member["first_name"], person.first_name)
        self.assertNotIn("email", member)
        self.assertNotIn("phone", member)

    def test_an_artist_of_the_team_cannot_change_it(self):
        person_id = str(self.generate_fixture_person().id)
        projects_service.add_team_member(self.project_id, person_id)
        artist_id = self.generate_fixture_user_cg_artist()["id"]
        projects_service.add_team_member(self.project_id, artist_id)
        newcomer_id = str(
            self.generate_fixture_person(
                first_name="Jane",
                desktop_login="jane.doe",
                email="jane.doe@example.com",
            ).id
        )
        path = f"data/projects/{self.project_id}/team"
        self.log_in_cg_artist()

        self.post(path, {"person_id": newcomer_id}, 403)
        self.put(f"{path}/{person_id}", {"role": "manager"}, 403)
        self.delete(f"{path}/{person_id}", 403)

        project = projects_service.get_project(self.project_id, relations=True)
        self.assertEqual(
            sorted(project["team"]), sorted([person_id, artist_id])
        )
        roles = projects_service.get_team_roles(self.project_id)
        self.assertIsNone(roles.get(person_id))

    def test_add_team_member(self):
        self.person_id = str(self.generate_fixture_person().id)
        self.post(
            f"data/projects/{self.project_id}/team",
            {"person_id": self.person_id},
        )
        project = projects_service.get_project(self.project_id, relations=True)
        self.assertEqual(project["team"], [str(self.person_id)])

    def test_remove_team_member(self):
        self.person_id = str(self.generate_fixture_person().id)
        projects_service.add_team_member(self.project_id, self.person_id)
        self.delete(f"data/projects/{self.project_id}/team/{self.person_id}")
        project = projects_service.get_project(self.project_id, relations=True)
        self.assertEqual(project["team"], [])

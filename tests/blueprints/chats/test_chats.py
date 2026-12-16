import os

from tests.base import ApiDBTestCase
from zou.app.models.chat_message import ChatMessage
from zou.app.services import chats_service, projects_service
from zou.app.stores import file_store
from zou.app.utils import thumbnail


class EventsRoutesTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp(expire_on_commit=False)

        self.generate_fixture_asset()
        self.generate_fixture_person()

    def generate_fixture_chat_message(self):
        chats_service.join_chat(self.asset.id, self.person.id)
        chat = chats_service.get_chat_raw(self.asset.id)
        return chats_service.create_chat_message(
            chat.id, self.user["id"], "Hello, World!"
        )

    def test_join_chat(self):
        self.post(f"/actions/user/chats/{self.asset.id}/join", {}, 200)
        chat = self.get(f"/data/entities/{self.asset.id}/chat")
        self.assertIn(str(self.user["id"]), chat["participants"])

    def test_leave_chat(self):
        self.post(f"/actions/user/chats/{self.asset.id}/join", {}, 200)
        self.delete(f"/actions/user/chats/{self.asset.id}/join")
        chat = self.get(f"/data/entities/{self.asset.id}/chat")
        self.assertNotIn(str(self.user["id"]), chat["participants"])

    def test_get_chats(self):
        self.generate_fixture_chat_message()
        self.post(f"/actions/user/chats/{self.asset.id}/join", {}, 200)
        chats = self.get(f"/data/user/chats")
        self.assertEqual(len(chats), 1)

    def test_get_chat(self):
        self.generate_fixture_chat_message()
        chat = self.get(f"/data/entities/{self.asset.id}/chat")
        db_chat = chats_service.get_chat(self.asset.id)
        self.assertEqual(chat["id"], db_chat["id"])
        self.assertEqual(
            [message["text"] for message in chat["messages"]],
            ["Hello, World!"],
        )

    def test_get_chat_messages(self):
        self.generate_fixture_chat_message()
        self.get(f"/data/entities/{self.asset.id}/chat")
        messages = self.get(f"/data/entities/{self.asset.id}/chat/messages")
        self.assertEqual(len(messages), 1)

    def test_post_chat_message(self):
        self.post(f"/actions/user/chats/{self.asset.id}/join", {}, 200)
        data = {"message": "Hello, World!"}
        self.post(f"/data/entities/{self.asset.id}/chat/messages", data)
        messages = self.get(f"/data/entities/{self.asset.id}/chat/messages")
        self.assertEqual(len(messages), 1)

    def test_get_chat_message(self):
        chat_message = self.generate_fixture_chat_message()
        message = self.get(
            f"/data/entities/{self.asset.id}/chat/messages/{chat_message['id']}"
        )
        self.assertEqual(message["id"], chat_message["id"])

    def test_post_chat_message_with_attachment(self):
        self.post(f"/actions/user/chats/{self.asset.id}/join", {}, 200)
        file_path_fixture = self.get_fixture_file_path(
            os.path.join("thumbnails", "th01.png"),
        )
        message = self.upload_file(
            f"/data/entities/{self.asset.id}/chat/messages",
            file_path_fixture,
            extra_fields={"message": "Hello, World!"},
        )
        chat_message = chats_service.get_chat_message(message["id"])
        self.assertEqual(message["text"], chat_message["text"])
        attachment_id = chat_message["attachment_files"][0]["id"]
        self.assertTrue(file_store.exists_file("attachments", attachment_id))
        self.assertTrue(file_store.exists_picture("thumbnails", attachment_id))
        size = thumbnail.get_dimensions(
            file_store.get_local_picture_path("thumbnails", attachment_id)
        )
        self.assertEqual(size, (150, 150))

    def test_delete_chat_message(self):
        chat_message = self.generate_fixture_chat_message()
        self.delete(
            f"/data/entities/{self.asset.id}/chat/messages/{chat_message['id']}"
        )
        self.assertRaises(
            Exception,
            chats_service.get_chat_message,
            chat_message["id"],
        )

    def test_a_deleted_chat_message_is_a_404(self):
        chat_message = self.generate_fixture_chat_message()
        path = (
            f"/data/entities/{self.asset.id}/chat/messages"
            f"/{chat_message['id']}"
        )
        self.delete(path)
        self.delete(path, 404)
        self.get(path, 404)

    def test_post_chat_message_refuses_a_non_participant(self):
        path = f"/data/entities/{self.asset.id}/chat/messages"
        self.post(path, {"message": "Hello, World!"}, 400)
        self.assertEqual(self.get(path), [])

    def test_a_message_is_reached_through_its_own_chat_only(self):
        chat_message = self.generate_fixture_chat_message()
        other_asset = self.generate_fixture_asset(name="Other")
        path = (
            f"/data/entities/{other_asset.id}/chat/messages"
            f"/{chat_message['id']}"
        )
        self.get(path, 403)
        self.delete(path, 403)
        self.assertIsNotNone(ChatMessage.get(chat_message["id"]))

    def test_delete_chat_message_of_someone_else_is_refused(self):
        chat_message = self.generate_fixture_chat_message()
        artist = self.generate_fixture_user_cg_artist()
        projects_service.add_team_member(self.project.id, artist["id"])
        self.log_in_cg_artist()
        self.delete(
            f"/data/entities/{self.asset.id}/chat/messages"
            f"/{chat_message['id']}",
            403,
        )
        self.assertIsNotNone(ChatMessage.get(chat_message["id"]))

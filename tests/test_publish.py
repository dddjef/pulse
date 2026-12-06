"""
Tests of version numbering, publish robustness, checkout restore and tool sandboxes.
"""
import os
import unittest
from unittest import mock

import utils
from pulse.api import Connection
from pulse.exception import PulseResourceLocked, PulseVersionConflict, PulseError

project_name = "publish_test"
storage_name = "main_storage"


class PublishTestCase(unittest.TestCase):
    def setUp(self):
        utils.reset_test_data()
        self.cnx = Connection(adapter="json_db", path=utils.json_db_path)
        self.cnx.add_repository(name=storage_name, adapter="file_storage",
                                path=utils.file_storage_path + "/" + storage_name)
        self.prj = self.cnx.create_project(
            project_name,
            utils.sandbox_work_path,
            default_repository=storage_name,
            product_user_root=utils.sandbox_products_path
        )

    def publish_new_file(self, work, filename):
        utils.add_file_to_directory(work.directory, filename)
        return work.publish()

    def repository_version_dir(self, resource_uri, version):
        return os.path.join(utils.file_storage_path, storage_name, project_name, resource_uri, str(version))


class TestVersions(PublishTestCase):
    def test_last_version_ignores_resources_sharing_a_prefix(self):
        work = self.prj.create_resource("anna-mdlx").checkout()
        self.publish_new_file(work, "a.txt")
        anna_mdl = self.prj.create_resource("anna-mdl")
        self.assertEqual(anna_mdl.get_last_version(), 0)
        # and the checkout of the unpublished resource works
        self.assertEqual(anna_mdl.checkout().version, 1)

    def test_last_version_after_nine_versions(self):
        resource = self.prj.create_resource("anna-mdl")
        work = resource.checkout()
        for i in range(10):
            self.publish_new_file(work, "file_%d.txt" % i)
        self.assertEqual(resource.get_last_version(), 10)
        self.assertEqual(self.prj.get_published_version("anna-mdl").version, 10)
        self.assertEqual(resource.list_versions(), list(range(1, 11)))


class TestPublishRobustness(PublishTestCase):
    def test_failed_upload_leaves_no_version_and_can_be_retried(self):
        resource = self.prj.create_resource("anna-mdl")
        work = resource.checkout()
        utils.add_file_to_directory(work.directory, "a.txt")
        repository = self.cnx.repositories[storage_name]
        original_upload = repository.upload_resource_commit

        def interrupted_upload(*args, **kwargs):
            original_upload(*args, **kwargs)  # files reach the repository...
            raise IOError("network lost")    # ...but the publish fails

        with mock.patch.object(repository, "upload_resource_commit", side_effect=interrupted_upload):
            with self.assertRaises(IOError):
                work.publish()

        self.assertEqual(resource.get_last_version(), 0)
        self.assertEqual(work.version, 1)
        # the retry succeeds, even if the repository already contains a partial upload
        published = work.publish()
        self.assertEqual(published.version, 1)
        self.assertEqual(resource.get_last_version(), 1)

    def test_version_being_published_by_someone_else(self):
        resource = self.prj.create_resource("anna-mdl")
        work = resource.checkout()
        utils.add_file_to_directory(work.directory, "a.txt")
        self.cnx.db.create(project_name, "PendingVersion", "anna-mdl@1", {"user": "joe"})
        with self.assertRaises(PulseVersionConflict):
            work.publish()
        # nothing has been written in the repository
        self.assertFalse(os.path.exists(self.repository_version_dir("anna-mdl", 1)))

    def test_interrupted_reservation_of_the_same_user_is_taken_over(self):
        resource = self.prj.create_resource("anna-mdl")
        work = resource.checkout()
        utils.add_file_to_directory(work.directory, "a.txt")
        self.cnx.db.create(project_name, "PendingVersion", "anna-mdl@1", {"user": self.cnx.user_name})
        self.assertEqual(work.publish().version, 1)

    def test_version_published_meanwhile_is_not_overwritten(self):
        resource = self.prj.create_resource("anna-mdl")
        work = resource.checkout()
        utils.add_file_to_directory(work.directory, "a.txt")
        # someone publishes V001 right after our version check : simulate it in the reservation
        original_create = self.cnx.db.create

        def create_then_concurrent_publish(project, entity_type, uri, data):
            original_create(project, entity_type, uri, data)
            if entity_type == "PendingVersion":
                original_create(project, "PublishedVersion", uri, {"version": 1})

        with mock.patch.object(self.cnx.db, "create", side_effect=create_then_concurrent_publish):
            with self.assertRaises(PulseVersionConflict):
                work.publish()
        self.assertFalse(os.path.exists(self.repository_version_dir("anna-mdl", 1)))

    def test_locked_resource_raises_a_specific_error(self):
        resource = self.prj.create_resource("anna-mdl")
        work = resource.checkout()
        utils.add_file_to_directory(work.directory, "a.txt")
        resource.set_lock(True, "joe", steal=True)    # the checkout locked it for us, joe takes it
        with self.assertRaises(PulseResourceLocked):
            work.publish()
        # still a PulseError for existing callers
        self.assertTrue(issubclass(PulseResourceLocked, PulseError))

    def test_deprecated_work_raises_a_version_conflict(self):
        resource = self.prj.create_resource("anna-mdl")
        work = resource.checkout()
        utils.add_file_to_directory(work.directory, "a.txt")
        # a tool publishes V001 from its own sandbox
        tool_prj = self.cnx.get_project(project_name)
        tool_prj.set_local_roots(utils.sandbox_work_path + "_tool", utils.sandbox_products_path + "_tool")
        tool_work = tool_prj.get_resource("anna-mdl").checkout()
        self.publish_new_file(tool_work, "b.txt")
        with self.assertRaises(PulseVersionConflict):
            work.publish()


class TestCheckout(PublishTestCase):
    def test_restore_last_products(self):
        resource = self.prj.create_resource("anna-mdl")
        work = resource.checkout()
        utils.add_file_to_directory(os.path.join(work.output_directory, "abc"), "anna.abc")
        self.publish_new_file(work, "a.txt")
        work.trash(no_backup=True)
        work = resource.checkout(restore_products="last")
        self.assertEqual(work.version, 2)
        self.assertTrue(os.path.exists(os.path.join(work.product_directory, "abc", "anna.abc")))

    def test_tool_sandbox_does_not_touch_the_user_sandbox(self):
        resource = self.prj.create_resource("anna-mdl")
        user_work = resource.checkout()
        user_file = utils.add_file_to_directory(user_work.directory, "user_file.txt")

        tool_prj = self.cnx.get_project(project_name)
        tool_prj.set_local_roots(utils.sandbox_work_path + "_tool", utils.sandbox_products_path + "_tool")
        tool_work = tool_prj.get_resource("anna-mdl").checkout()
        self.assertTrue(tool_work.directory.startswith(utils.sandbox_work_path + "_tool"))
        published = self.publish_new_file(tool_work, "tool_file.txt")
        self.assertEqual(published.version, 1)

        # the user work is untouched
        self.assertTrue(os.path.exists(user_file))
        self.assertFalse(os.path.exists(os.path.join(user_work.directory, "tool_file.txt")))


if __name__ == '__main__':
    unittest.main()

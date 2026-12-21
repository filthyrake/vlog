"""
Tests for the admin API endpoints.

Includes both database-level tests and HTTP-level tests using FastAPI TestClient.
"""

import io
import secrets
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import sqlalchemy as sa
from conftest import reload_api_database
from fastapi import HTTPException

from api.database import (
    admin_sessions,
    categories,
    playback_sessions,
    quality_progress,
    transcoding_jobs,
    transcriptions,
    users,
    video_qualities,
    videos,
    worker_api_keys,
    workers,
)
from api.db_urls import sync_database_url
from api.enums import TranscriptionStatus, VideoStatus
from api.errors import is_unique_violation

# ============================================================================
# HTTP-Level Tests using FastAPI TestClient
# ============================================================================


class TestAdminAPIHTTP:
    """HTTP-level tests for admin API endpoints using TestClient."""

    def test_health_check(self, admin_client):
        """Test health check endpoint."""
        response = admin_client.get("/health")
        assert response.status_code in [200, 503]
        data = response.json()
        assert "status" in data
        assert "checks" in data


class TestCategoryEndpointsHTTP:
    """HTTP-level tests for category endpoints."""

    def test_list_categories_empty(self, admin_client):
        """Test listing categories when empty."""
        response = admin_client.get("/api/categories")
        assert response.status_code == 200
        assert isinstance(response.json(), list)

    @pytest.mark.asyncio
    async def test_list_categories_with_data(self, admin_client, sample_category):
        """Test listing categories with data."""
        response = admin_client.get("/api/categories")
        assert response.status_code == 200
        data = response.json()
        assert len(data) >= 1
        assert any(c["slug"] == "test-category" for c in data)

    def test_create_category(self, admin_client):
        """Test creating a new category."""
        response = admin_client.post(
            "/api/categories",
            json={"name": "New Category", "description": "A new test category"},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["name"] == "New Category"
        assert data["slug"] == "new-category"

    @pytest.mark.asyncio
    async def test_create_category_duplicate_fails(self, admin_client, sample_category):
        """Test creating category with duplicate name fails."""
        response = admin_client.post(
            "/api/categories",
            json={"name": "Test Category", "description": "Duplicate"},
        )
        assert response.status_code == 400
        assert "already exists" in response.json()["detail"]

    @pytest.mark.asyncio
    async def test_delete_category(self, admin_client, sample_category):
        """Test deleting a category."""
        response = admin_client.delete(f"/api/categories/{sample_category['id']}")
        assert response.status_code == 200
        assert response.json()["status"] == "ok"

    def test_delete_category_not_found(self, admin_client):
        """Test deleting non-existent category returns 404."""
        response = admin_client.delete("/api/categories/99999")
        assert response.status_code == 404


class TestVideoUploadHTTP:
    """HTTP-level tests for video upload endpoint."""

    def test_upload_video_success(self, admin_client, test_storage):
        """Test successful video upload."""
        # Create a minimal video file (just bytes for testing)
        file_content = b"fake video content for testing"
        response = admin_client.post(
            "/api/videos",
            files={"file": ("test_video.mp4", io.BytesIO(file_content), "video/mp4")},
            data={"title": "Test Upload", "description": "A test video upload"},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "ok"
        assert "video_id" in data
        assert "slug" in data

    def test_upload_video_missing_title(self, admin_client):
        """Test upload with missing title fails."""
        file_content = b"fake video content"
        response = admin_client.post(
            "/api/videos",
            files={"file": ("test.mp4", io.BytesIO(file_content), "video/mp4")},
            data={"title": "", "description": "test"},
        )
        # FastAPI returns 422 for validation errors, 400 for custom validation
        assert response.status_code in [400, 422]

    def test_upload_video_title_too_long(self, admin_client):
        """Test upload with title too long fails."""
        file_content = b"fake video content"
        response = admin_client.post(
            "/api/videos",
            files={"file": ("test.mp4", io.BytesIO(file_content), "video/mp4")},
            data={"title": "x" * 300, "description": "test"},
        )
        assert response.status_code == 400
        assert "255 characters" in response.json()["detail"]

    def test_upload_video_invalid_extension(self, admin_client):
        """Test upload with invalid file extension fails."""
        file_content = b"fake content"
        response = admin_client.post(
            "/api/videos",
            files={"file": ("test.exe", io.BytesIO(file_content), "application/octet-stream")},
            data={"title": "Test", "description": "test"},
        )
        assert response.status_code == 400
        assert "Invalid file type" in response.json()["detail"]

    def test_upload_video_all_allowed_extensions(self, admin_client, test_storage):
        """Test upload with all allowed video extensions."""
        allowed_extensions = [".mp4", ".mkv", ".webm", ".mov", ".avi"]
        for ext in allowed_extensions:
            file_content = b"fake video content"
            response = admin_client.post(
                "/api/videos",
                files={"file": (f"test{ext}", io.BytesIO(file_content), "video/mp4")},
                data={"title": f"Test {ext}", "description": "test"},
            )
            assert response.status_code == 200, f"Failed for extension {ext}"

    def test_upload_content_length_too_large_rejected_early(self, admin_client, monkeypatch):
        """Test that uploads with Content-Length exceeding MAX_UPLOAD_SIZE are rejected early."""
        import api.admin

        # Patch MAX_UPLOAD_SIZE in the admin module (where it's imported)
        monkeypatch.setattr(api.admin, "MAX_UPLOAD_SIZE", 1000)  # 1KB limit

        # Send request with Content-Length header larger than limit
        file_content = b"x" * 100  # Small actual content
        response = admin_client.post(
            "/api/videos",
            files={"file": ("test.mp4", io.BytesIO(file_content), "video/mp4")},
            data={"title": "Test", "description": "test"},
            headers={"Content-Length": "2000"},  # Larger than 1KB limit
        )
        assert response.status_code == 413
        assert "File too large" in response.json()["detail"]

    def test_upload_content_length_at_limit_allowed(self, admin_client, test_storage, monkeypatch):
        """Test that uploads with Content-Length at exactly MAX_UPLOAD_SIZE are allowed."""
        import api.admin

        # Patch MAX_UPLOAD_SIZE in the admin module
        monkeypatch.setattr(api.admin, "MAX_UPLOAD_SIZE", 10000)  # 10KB limit

        # Send request with Content-Length header at limit
        file_content = b"fake video content"
        response = admin_client.post(
            "/api/videos",
            files={"file": ("test.mp4", io.BytesIO(file_content), "video/mp4")},
            data={"title": "Test At Limit", "description": "test"},
            headers={"Content-Length": "10000"},  # Exactly at limit
        )
        # Should not be rejected for Content-Length (may succeed or fail for other reasons)
        assert response.status_code != 413
        if response.status_code >= 400:
            assert "File too large" not in response.json().get("detail", "")

    @pytest.mark.asyncio
    async def test_upload_cleanup_on_file_save_failure(self, admin_client, test_database, test_storage, monkeypatch):
        """Test that database record is cleaned up when file save fails."""
        # Get initial video count
        initial_count = await test_database.fetch_val("SELECT COUNT(*) FROM videos")

        # Mock save_upload_with_size_limit to raise HTTPException (like real failures)
        async def mock_save_upload(*args, **kwargs):
            raise HTTPException(status_code=500, detail="Simulated disk I/O error")

        # Import the admin module to patch it
        import api.admin

        # Patch the function in the admin module
        monkeypatch.setattr(api.admin, "save_upload_with_size_limit", mock_save_upload)

        # Attempt upload which should fail
        file_content = b"fake video content"
        response = admin_client.post(
            "/api/videos",
            files={"file": ("test.mp4", io.BytesIO(file_content), "video/mp4")},
            data={"title": "Test Upload Failure", "description": "Should fail and cleanup"},
        )

        # Upload should fail with 500 status
        assert response.status_code == 500
        assert "Simulated disk I/O error" in response.json()["detail"]

        # Verify no orphan record was created - count should be the same
        final_count = await test_database.fetch_val("SELECT COUNT(*) FROM videos")
        assert final_count == initial_count, "Database record was not cleaned up after upload failure"

    @pytest.mark.asyncio
    async def test_upload_cleanup_on_job_creation_failure(self, admin_client, test_database, test_storage, monkeypatch):
        """A failed job insert leaves neither an orphan video nor uploaded media."""
        from unittest.mock import AsyncMock

        from api import admin

        monkeypatch.setattr(admin, "create_or_reset_transcoding_job", AsyncMock(side_effect=RuntimeError("job insert failed")))
        initial_count = await test_database.fetch_val("SELECT COUNT(*) FROM videos")
        response = admin_client.post(
            "/api/videos", files={"file": ("test.mp4", b"test upload", "video/mp4")},
            data={"title": "Failed job upload"},
        )
        assert response.status_code == 500
        assert await test_database.fetch_val("SELECT COUNT(*) FROM videos") == initial_count
        assert not list(test_storage["uploads"].iterdir())
        assert not (test_storage["videos"] / "failed-job-upload").exists()


class TestVideoManagementHTTP:
    """HTTP-level tests for video management endpoints."""

    @pytest.mark.asyncio
    async def test_list_all_videos(self, admin_client, sample_video):
        """Test listing all videos."""
        response = admin_client.get("/api/videos")
        assert response.status_code == 200
        data = response.json()
        assert len(data["videos"]) >= 1
        assert "has_more" in data
        assert "next_cursor" in data

    @pytest.mark.asyncio
    async def test_list_videos_by_status(self, admin_client, test_database, sample_category):
        """Test filtering videos by status."""
        now = datetime.now(timezone.utc)
        # Note: duration is required by VideoListResponse schema, even for pending videos
        await test_database.execute(
            videos.insert().values(
                title="Pending Video",
                slug="pending-video-admin",
                description="A pending video",
                duration=0.0,  # Required by schema
                status=VideoStatus.PENDING,
                created_at=now,
            )
        )
        await test_database.execute(
            videos.insert().values(
                title="Ready Video",
                slug="ready-video-admin",
                description="A ready video",
                duration=60.0,
                status=VideoStatus.READY,
                created_at=now,
                published_at=now,
            )
        )

        response = admin_client.get("/api/videos?status=pending")
        assert response.status_code == 200
        data = response.json()
        assert all(v["status"] == "pending" for v in data["videos"])

    @pytest.mark.asyncio
    async def test_get_video_by_id(self, admin_client, sample_video):
        """Test getting video by ID."""
        response = admin_client.get(f"/api/videos/{sample_video['id']}")
        assert response.status_code == 200
        data = response.json()
        assert data["id"] == sample_video["id"]
        assert data["title"] == "Test Video"

    def test_get_video_not_found(self, admin_client):
        """Test getting non-existent video returns 404."""
        response = admin_client.get("/api/videos/99999")
        assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_update_video_metadata(self, admin_client, sample_video):
        """Test updating video metadata."""
        response = admin_client.put(
            f"/api/videos/{sample_video['id']}",
            data={"title": "Updated Title", "description": "Updated description"},
        )
        assert response.status_code == 200
        assert response.json()["status"] == "ok"

        # Verify update
        response = admin_client.get(f"/api/videos/{sample_video['id']}")
        data = response.json()
        assert data["title"] == "Updated Title"
        assert data["description"] == "Updated description"

    def test_update_video_title_too_long(self, admin_client, sample_video):
        """Test updating video with title too long fails."""
        response = admin_client.put(
            f"/api/videos/{sample_video['id']}",
            data={"title": "x" * 300},
        )
        assert response.status_code == 400
        assert "255 characters" in response.json()["detail"]

    def test_update_video_description_too_long(self, admin_client, sample_video):
        """Test updating video with description too long fails."""
        response = admin_client.put(
            f"/api/videos/{sample_video['id']}",
            data={"description": "x" * 6000},
        )
        assert response.status_code == 400
        assert "5000 characters" in response.json()["detail"]

    def test_update_video_empty_title(self, admin_client, sample_video):
        """Test updating video with empty title fails."""
        response = admin_client.put(
            f"/api/videos/{sample_video['id']}",
            data={"title": "   "},
        )
        assert response.status_code == 400
        assert "required" in response.json()["detail"]

    @pytest.mark.asyncio
    async def test_soft_delete_video(self, admin_client, sample_video, test_storage):
        """Test soft-deleting a video."""
        response = admin_client.delete(f"/api/videos/{sample_video['id']}")
        assert response.status_code == 200
        assert "archive" in response.json()["message"]

    @pytest.mark.asyncio
    async def test_permanent_delete_video(self, admin_client, sample_video, test_storage):
        """Test permanently deleting a video."""
        response = admin_client.delete(f"/api/videos/{sample_video['id']}?permanent=true")
        assert response.status_code == 200
        assert "permanently" in response.json()["message"]

        # Verify deletion
        response = admin_client.get(f"/api/videos/{sample_video['id']}")
        assert response.status_code == 404

    def test_delete_video_not_found(self, admin_client):
        """Test deleting non-existent video returns 404."""
        response = admin_client.delete("/api/videos/99999")
        assert response.status_code == 404


class TestVideoPublishHTTP:
    """HTTP-level tests for video publish/unpublish endpoints."""

    @pytest.mark.asyncio
    async def test_unpublish_video_success(self, admin_client, sample_video):
        """Test unpublishing a published video sets published_at to null."""
        # sample_video is published by default
        response = admin_client.post(f"/api/videos/{sample_video['id']}/unpublish")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "ok"
        assert data["published"] is False

        # Verify video is now unpublished
        get_response = admin_client.get(f"/api/videos/{sample_video['id']}")
        assert get_response.status_code == 200
        video_data = get_response.json()
        assert video_data["published_at"] is None

    @pytest.mark.asyncio
    async def test_unpublish_already_unpublished_video(self, admin_client, test_database, sample_category):
        """Test unpublishing an already unpublished video is idempotent."""
        # Create a video without published_at
        now = datetime.now(timezone.utc)
        video_id = await test_database.execute(
            videos.insert().values(
                title="Unpublished Video",
                slug="unpublished-video",
                description="A video that was never published",
                category_id=sample_category["id"],
                duration=60.0,
                source_width=1920,
                source_height=1080,
                status=VideoStatus.READY,
                created_at=now,
                published_at=None,  # Not published
            )
        )

        response = admin_client.post(f"/api/videos/{video_id}/unpublish")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "ok"
        assert data["published"] is False

    def test_unpublish_video_not_found(self, admin_client):
        """Test unpublishing a non-existent video returns 404."""
        response = admin_client.post("/api/videos/99999/unpublish")
        assert response.status_code == 404
        assert "not found" in response.json()["detail"].lower()

    @pytest.mark.asyncio
    async def test_unpublish_deleted_video_fails(self, admin_client, sample_deleted_video):
        """Test unpublishing a soft-deleted video returns 400."""
        response = admin_client.post(f"/api/videos/{sample_deleted_video['id']}/unpublish")
        assert response.status_code == 400
        assert "deleted" in response.json()["detail"].lower()

    @pytest.mark.asyncio
    async def test_publish_then_unpublish_video(self, admin_client, test_database, sample_category):
        """Test full publish/unpublish cycle."""
        # Create an unpublished video
        now = datetime.now(timezone.utc)
        video_id = await test_database.execute(
            videos.insert().values(
                title="Cycle Test Video",
                slug="cycle-test-video",
                description="Testing publish/unpublish cycle",
                category_id=sample_category["id"],
                duration=90.0,
                source_width=1920,
                source_height=1080,
                status=VideoStatus.READY,
                created_at=now,
                published_at=None,  # Start unpublished
            )
        )

        # Publish the video
        pub_response = admin_client.post(f"/api/videos/{video_id}/publish")
        assert pub_response.status_code == 200
        assert pub_response.json()["published"] is True

        # Verify it's published
        get_response = admin_client.get(f"/api/videos/{video_id}")
        assert get_response.json()["published_at"] is not None

        # Unpublish the video
        unpub_response = admin_client.post(f"/api/videos/{video_id}/unpublish")
        assert unpub_response.status_code == 200
        assert unpub_response.json()["published"] is False

        # Verify it's unpublished
        get_response = admin_client.get(f"/api/videos/{video_id}")
        assert get_response.json()["published_at"] is None


class TestVideoRestoreHTTP:
    """HTTP-level tests for video restore endpoint."""

    @pytest.mark.asyncio
    async def test_restore_deleted_video(self, admin_client, sample_deleted_video, test_storage):
        """Test restoring a soft-deleted video."""
        response = admin_client.post(f"/api/videos/{sample_deleted_video['id']}/restore")
        assert response.status_code == 200
        assert "restored" in response.json()["message"]

    @pytest.mark.asyncio
    async def test_restore_non_deleted_video(self, admin_client, sample_video):
        """Test restoring a video that isn't deleted fails."""
        response = admin_client.post(f"/api/videos/{sample_video['id']}/restore")
        assert response.status_code == 400
        assert "not deleted" in response.json()["detail"]

    def test_restore_not_found(self, admin_client):
        """Test restoring non-existent video returns 404."""
        response = admin_client.post("/api/videos/99999/restore")
        assert response.status_code == 404


class TestVideoRetryHTTP:
    """HTTP-level tests for video retry endpoint."""

    @pytest.mark.asyncio
    async def test_retry_failed_video(self, admin_client, test_database, sample_category, test_storage):
        """Test retrying a failed video."""
        now = datetime.now(timezone.utc)
        video_id = await test_database.execute(
            videos.insert().values(
                title="Failed Video",
                slug="failed-video",
                status=VideoStatus.FAILED,
                error_message="Transcoding failed",
                created_at=now,
            )
        )

        # Create a dummy source file
        source_file = test_storage["uploads"] / f"{video_id}.mp4"
        source_file.write_bytes(b"fake video content")

        response = admin_client.post(f"/api/videos/{video_id}/retry")
        assert response.status_code == 200
        assert "retry" in response.json()["message"]

    @pytest.mark.asyncio
    async def test_retry_non_failed_video(self, admin_client, sample_video):
        """Test retrying a non-failed video fails."""
        response = admin_client.post(f"/api/videos/{sample_video['id']}/retry")
        assert response.status_code == 400
        assert "not in failed state" in response.json()["detail"]

    def test_retry_not_found(self, admin_client):
        """Test retrying non-existent video returns 404."""
        response = admin_client.post("/api/videos/99999/retry")
        assert response.status_code == 404


class TestVideoReUploadHTTP:
    """HTTP-level tests for video re-upload endpoint."""

    @pytest.mark.asyncio
    async def test_re_upload_video(self, admin_client, sample_video, test_storage):
        """Test re-uploading a video."""
        # Create video directory
        video_dir = test_storage["videos"] / sample_video["slug"]
        video_dir.mkdir(parents=True, exist_ok=True)

        file_content = b"new video content"
        response = admin_client.post(
            f"/api/videos/{sample_video['id']}/re-upload",
            files={"file": ("new_video.mp4", io.BytesIO(file_content), "video/mp4")},
        )
        assert response.status_code == 200
        assert "reprocessing" in response.json()["message"]

    @pytest.mark.asyncio
    async def test_re_upload_deleted_video(self, admin_client, sample_deleted_video):
        """Test re-uploading a deleted video fails."""
        file_content = b"new video content"
        response = admin_client.post(
            f"/api/videos/{sample_deleted_video['id']}/re-upload",
            files={"file": ("new_video.mp4", io.BytesIO(file_content), "video/mp4")},
        )
        assert response.status_code == 400
        assert "deleted" in response.json()["detail"]

    def test_re_upload_not_found(self, admin_client):
        """Test re-uploading non-existent video returns 404."""
        file_content = b"new video content"
        response = admin_client.post(
            "/api/videos/99999/re-upload",
            files={"file": ("new_video.mp4", io.BytesIO(file_content), "video/mp4")},
        )
        assert response.status_code == 404

    def test_re_upload_invalid_extension(self, admin_client, sample_video):
        """Test re-upload with invalid file extension fails."""
        file_content = b"new content"
        response = admin_client.post(
            f"/api/videos/{sample_video['id']}/re-upload",
            files={"file": ("new_video.exe", io.BytesIO(file_content), "application/octet-stream")},
        )
        assert response.status_code == 400
        assert "Invalid file type" in response.json()["detail"]


class TestTranscriptionEndpointsHTTP:
    """HTTP-level tests for transcription endpoints."""

    @pytest.mark.asyncio
    async def test_get_transcript_none(self, admin_client, sample_video):
        """Test getting transcript when none exists."""
        response = admin_client.get(f"/api/videos/{sample_video['id']}/transcript")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "none"

    @pytest.mark.asyncio
    async def test_trigger_transcription(self, admin_client, sample_video):
        """Test triggering transcription."""
        response = admin_client.post(f"/api/videos/{sample_video['id']}/transcribe")
        assert response.status_code == 200
        assert "queued" in response.json()["message"]

    @pytest.mark.asyncio
    async def test_trigger_transcription_pending_video(self, admin_client, sample_pending_video):
        """Test triggering transcription for non-ready video fails."""
        response = admin_client.post(f"/api/videos/{sample_pending_video['id']}/transcribe")
        assert response.status_code == 400
        assert "must be ready" in response.json()["detail"]

    @pytest.mark.asyncio
    async def test_update_transcript(self, admin_client, test_database, sample_video):
        """Test updating transcript text."""
        # Create a transcription record first
        await test_database.execute(
            transcriptions.insert().values(
                video_id=sample_video["id"],
                status=TranscriptionStatus.COMPLETED,
                transcript_text="Original text",
                word_count=2,
            )
        )

        response = admin_client.put(
            f"/api/videos/{sample_video['id']}/transcript",
            json={"text": "Updated transcript text with more words"},
        )
        assert response.status_code == 200
        assert response.json()["word_count"] == 6

    @pytest.mark.asyncio
    async def test_update_transcript_not_found(self, admin_client, sample_video):
        """Test updating non-existent transcript returns 404."""
        response = admin_client.put(
            f"/api/videos/{sample_video['id']}/transcript",
            json={"text": "Updated text"},
        )
        assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_delete_transcript(self, admin_client, test_database, sample_video):
        """Test deleting a transcript."""
        await test_database.execute(
            transcriptions.insert().values(
                video_id=sample_video["id"],
                status=TranscriptionStatus.COMPLETED,
                transcript_text="Some text",
            )
        )

        response = admin_client.delete(f"/api/videos/{sample_video['id']}/transcript")
        assert response.status_code == 200
        assert "deleted" in response.json()["message"]

    @pytest.mark.asyncio
    async def test_delete_transcript_not_found(self, admin_client, sample_video):
        """Test deleting non-existent transcript returns 404."""
        response = admin_client.delete(f"/api/videos/{sample_video['id']}/transcript")
        assert response.status_code == 404


class TestVideoProgressHTTP:
    """HTTP-level tests for video progress endpoint."""

    @pytest.mark.asyncio
    async def test_get_progress_ready(self, admin_client, sample_video):
        """Test getting progress for ready video."""
        response = admin_client.get(f"/api/videos/{sample_video['id']}/progress")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "ready"
        assert data["progress_percent"] == 100

    @pytest.mark.asyncio
    async def test_get_progress_pending(self, admin_client, sample_pending_video):
        """Test getting progress for pending video."""
        response = admin_client.get(f"/api/videos/{sample_pending_video['id']}/progress")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "pending"
        assert data["progress_percent"] == 0

    def test_get_progress_not_found(self, admin_client):
        """Test getting progress for non-existent video returns 404."""
        response = admin_client.get("/api/videos/99999/progress")
        assert response.status_code == 404


class TestArchivedVideosHTTP:
    """HTTP-level tests for archived videos endpoint."""

    @pytest.mark.asyncio
    async def test_list_archived_videos(self, admin_client, sample_deleted_video):
        """Test listing archived videos."""
        response = admin_client.get("/api/videos/archived")
        assert response.status_code == 200
        data = response.json()
        assert "videos" in data
        assert "total" in data
        assert len(data["videos"]) >= 1
        assert data["total"] >= 1
        assert any(v["id"] == sample_deleted_video["id"] for v in data["videos"])

    @pytest.mark.asyncio
    async def test_list_archived_videos_pagination(self, admin_client, test_database, sample_category):
        """Test pagination for archived videos endpoint."""
        from datetime import datetime, timezone

        from api.database import videos
        from api.enums import VideoStatus

        now = datetime.now(timezone.utc)

        # Create multiple archived videos
        for i in range(5):
            await test_database.execute(
                videos.insert().values(
                    title=f"Archived Video {i}",
                    slug=f"archived-test-{i}",
                    status=VideoStatus.READY,
                    created_at=now,
                    deleted_at=now,
                )
            )

        # Test with default pagination
        response = admin_client.get("/api/videos/archived")
        assert response.status_code == 200
        data = response.json()
        assert "total" in data
        assert data["total"] >= 5

        # Test with limit
        response = admin_client.get("/api/videos/archived?limit=2")
        assert response.status_code == 200
        data = response.json()
        assert len(data["videos"]) == 2
        assert data["total"] >= 5

        # Test with offset
        response = admin_client.get("/api/videos/archived?limit=2&offset=2")
        assert response.status_code == 200
        data = response.json()
        assert len(data["videos"]) >= 1  # At least one more
        assert data["total"] >= 5

        # Test with offset beyond total
        response = admin_client.get("/api/videos/archived?offset=1000")
        assert response.status_code == 200
        data = response.json()
        assert len(data["videos"]) == 0
        assert data["total"] >= 5


class TestAnalyticsAdminHTTP:
    """HTTP-level tests for admin analytics endpoints."""

    def test_analytics_overview(self, admin_client):
        """Test analytics overview endpoint."""
        response = admin_client.get("/api/analytics/overview")
        assert response.status_code == 200
        data = response.json()
        assert "total_views" in data
        assert "unique_viewers" in data
        assert "total_watch_time_hours" in data

    def test_analytics_videos(self, admin_client):
        """Test analytics videos list endpoint."""
        response = admin_client.get("/api/analytics/videos")
        assert response.status_code == 200
        data = response.json()
        assert "videos" in data
        assert "total_count" in data

    @pytest.mark.asyncio
    async def test_analytics_video_detail(self, admin_client, sample_video):
        """Test analytics video detail endpoint."""
        response = admin_client.get(f"/api/analytics/videos/{sample_video['id']}")
        assert response.status_code == 200
        data = response.json()
        assert data["video_id"] == sample_video["id"]
        assert "total_views" in data
        assert "completion_rate" in data

    def test_analytics_video_detail_not_found(self, admin_client):
        """Test analytics for non-existent video returns 404."""
        response = admin_client.get("/api/analytics/videos/99999")
        assert response.status_code == 404

    def test_analytics_trends(self, admin_client):
        """Test analytics trends endpoint."""
        response = admin_client.get("/api/analytics/trends")
        assert response.status_code == 200
        data = response.json()
        assert "period" in data
        assert "data" in data


# ============================================================================
# Database-Level Tests (existing tests)
# ============================================================================


class TestCategoryManagement:
    """Tests for category CRUD operations."""

    @pytest.mark.asyncio
    async def test_create_category(self, test_database):
        """Test creating a new category."""
        now = datetime.now(timezone.utc)
        result = await test_database.execute(
            categories.insert().values(
                name="New Category",
                slug="new-category",
                description="A brand new category",
                created_at=now,
            )
        )

        assert result > 0

        category = await test_database.fetch_one(categories.select().where(categories.c.id == result))
        assert category["name"] == "New Category"
        assert category["slug"] == "new-category"

    @pytest.mark.asyncio
    async def test_create_category_duplicate_slug_fails(self, test_database, sample_category):
        """Test creating category with duplicate slug fails."""
        with pytest.raises(Exception) as exc_info:
            await test_database.execute(
                categories.insert().values(
                    name="Another Category",
                    slug="test-category",  # Same as sample_category
                    created_at=datetime.now(timezone.utc),
                )
            )

        # Verify it's a unique constraint violation
        assert is_unique_violation(exc_info.value, column="slug")

    @pytest.mark.asyncio
    async def test_delete_category(self, test_database, sample_category):
        """Test deleting a category."""
        category_id = sample_category["id"]

        await test_database.execute(categories.delete().where(categories.c.id == category_id))

        result = await test_database.fetch_one(categories.select().where(categories.c.id == category_id))
        assert result is None

    @pytest.mark.asyncio
    async def test_delete_category_unassigns_videos(self, test_database, sample_video, sample_category):
        """Test deleting category sets video category_id to NULL."""
        category_id = sample_category["id"]
        video_id = sample_video["id"]

        # First unassign videos from category
        await test_database.execute(videos.update().where(videos.c.category_id == category_id).values(category_id=None))

        # Then delete category
        await test_database.execute(categories.delete().where(categories.c.id == category_id))

        # Verify video still exists but without category
        video = await test_database.fetch_one(videos.select().where(videos.c.id == video_id))
        assert video is not None
        assert video["category_id"] is None


class TestVideoManagement:
    """Tests for video CRUD operations."""

    @pytest.mark.asyncio
    async def test_list_all_videos_includes_all_statuses(self, test_database, sample_category):
        """Test admin video list includes non-ready videos."""
        now = datetime.now(timezone.utc)

        # Create videos with different statuses
        for status in [VideoStatus.PENDING, VideoStatus.PROCESSING, VideoStatus.READY, VideoStatus.FAILED]:
            await test_database.execute(
                videos.insert().values(
                    title=f"{status} Video",
                    slug=f"{status}-video",
                    status=status,
                    created_at=now,
                )
            )

        result = await test_database.fetch_all(videos.select().where(videos.c.deleted_at.is_(None)))
        assert len(result) == 4

    @pytest.mark.asyncio
    async def test_update_video_metadata(self, test_database, sample_video):
        """Test updating video metadata."""
        video_id = sample_video["id"]

        await test_database.execute(
            videos.update()
            .where(videos.c.id == video_id)
            .values(
                title="Updated Title",
                description="Updated description",
            )
        )

        video = await test_database.fetch_one(videos.select().where(videos.c.id == video_id))
        assert video["title"] == "Updated Title"
        assert video["description"] == "Updated description"

    @pytest.mark.asyncio
    async def test_update_video_category(self, test_database, sample_video, sample_category):
        """Test changing video category."""
        video_id = sample_video["id"]

        # Create a new category
        new_category_id = await test_database.execute(
            categories.insert().values(
                name="New Category",
                slug="new-category",
                created_at=datetime.now(timezone.utc),
            )
        )

        await test_database.execute(videos.update().where(videos.c.id == video_id).values(category_id=new_category_id))

        video = await test_database.fetch_one(videos.select().where(videos.c.id == video_id))
        assert video["category_id"] == new_category_id

    @pytest.mark.asyncio
    async def test_soft_delete_video(self, test_database, sample_video):
        """Test soft-deleting a video."""
        video_id = sample_video["id"]
        now = datetime.now(timezone.utc)

        await test_database.execute(videos.update().where(videos.c.id == video_id).values(deleted_at=now))

        video = await test_database.fetch_one(videos.select().where(videos.c.id == video_id))
        assert video["deleted_at"] is not None

    @pytest.mark.asyncio
    async def test_restore_video(self, test_database, sample_video):
        """Test restoring a soft-deleted video."""
        video_id = sample_video["id"]

        # First soft-delete
        await test_database.execute(
            videos.update().where(videos.c.id == video_id).values(deleted_at=datetime.now(timezone.utc))
        )

        # Then restore
        await test_database.execute(videos.update().where(videos.c.id == video_id).values(deleted_at=None))

        video = await test_database.fetch_one(videos.select().where(videos.c.id == video_id))
        assert video["deleted_at"] is None

    @pytest.mark.asyncio
    async def test_permanent_delete_video(self, test_database, sample_video_with_qualities):
        """Test permanently deleting a video and related records."""
        video_id = sample_video_with_qualities["id"]

        # Delete related records first (respecting foreign keys)
        await test_database.execute(video_qualities.delete().where(video_qualities.c.video_id == video_id))
        await test_database.execute(playback_sessions.delete().where(playback_sessions.c.video_id == video_id))
        await test_database.execute(transcriptions.delete().where(transcriptions.c.video_id == video_id))

        # Delete the video
        await test_database.execute(videos.delete().where(videos.c.id == video_id))

        # Verify everything is gone
        video = await test_database.fetch_one(videos.select().where(videos.c.id == video_id))
        assert video is None

        qualities = await test_database.fetch_all(
            video_qualities.select().where(video_qualities.c.video_id == video_id)
        )
        assert len(qualities) == 0


class TestVideoRetry:
    """Tests for video retry functionality."""

    @pytest.mark.asyncio
    async def test_retry_failed_video(self, test_database, sample_category):
        """Test retrying a failed video."""
        now = datetime.now(timezone.utc)

        video_id = await test_database.execute(
            videos.insert().values(
                title="Failed Video",
                slug="failed-video",
                status=VideoStatus.FAILED,
                error_message="Transcoding failed",
                created_at=now,
            )
        )

        # Reset to pending
        await test_database.execute(
            videos.update()
            .where(videos.c.id == video_id)
            .values(
                status=VideoStatus.PENDING,
                error_message=None,
            )
        )

        video = await test_database.fetch_one(videos.select().where(videos.c.id == video_id))
        assert video["status"] == VideoStatus.PENDING
        assert video["error_message"] is None


class TestTranscriptionManagement:
    """Tests for transcription management."""

    @pytest.mark.asyncio
    async def test_create_transcription_record(self, test_database, sample_video):
        """Test creating a transcription record."""
        video_id = sample_video["id"]

        await test_database.execute(
            transcriptions.insert().values(
                video_id=video_id,
                status=TranscriptionStatus.PENDING,
            )
        )

        result = await test_database.fetch_one(transcriptions.select().where(transcriptions.c.video_id == video_id))
        assert result["status"] == TranscriptionStatus.PENDING

    @pytest.mark.asyncio
    async def test_update_transcription_text(self, test_database, sample_video):
        """Test updating transcription text."""
        video_id = sample_video["id"]

        await test_database.execute(
            transcriptions.insert().values(
                video_id=video_id,
                status=TranscriptionStatus.COMPLETED,
                transcript_text="Original text",
                word_count=2,
            )
        )

        # Update text
        new_text = "Updated transcription text with more words"
        await test_database.execute(
            transcriptions.update()
            .where(transcriptions.c.video_id == video_id)
            .values(
                transcript_text=new_text,
                word_count=6,
            )
        )

        result = await test_database.fetch_one(transcriptions.select().where(transcriptions.c.video_id == video_id))
        assert result["transcript_text"] == new_text
        assert result["word_count"] == 6

    @pytest.mark.asyncio
    async def test_delete_transcription(self, test_database, sample_video):
        """Test deleting a transcription."""
        video_id = sample_video["id"]

        await test_database.execute(
            transcriptions.insert().values(
                video_id=video_id,
                status=TranscriptionStatus.COMPLETED,
            )
        )

        await test_database.execute(transcriptions.delete().where(transcriptions.c.video_id == video_id))

        result = await test_database.fetch_one(transcriptions.select().where(transcriptions.c.video_id == video_id))
        assert result is None


class TestAnalyticsAdmin:
    """Tests for admin analytics queries."""

    @pytest.mark.asyncio
    async def test_count_total_views(self, test_database, sample_playback_session):
        """Test counting total views."""
        import sqlalchemy as sa

        count = await test_database.fetch_val(sa.select(sa.func.count()).select_from(playback_sessions))
        assert count == 1

    @pytest.mark.asyncio
    async def test_sum_watch_time(self, test_database, sample_playback_session):
        """Test summing total watch time."""
        import sqlalchemy as sa

        total = await test_database.fetch_val(
            sa.select(sa.func.sum(playback_sessions.c.duration_watched)).select_from(playback_sessions)
        )
        assert total == 60.0  # From sample_playback_session fixture

    @pytest.mark.asyncio
    async def test_count_completed_sessions(self, test_database, sample_video):
        """Test counting completed sessions."""
        import uuid

        import sqlalchemy as sa

        # Create a completed session
        await test_database.execute(
            playback_sessions.insert().values(
                video_id=sample_video["id"],
                session_token=str(uuid.uuid4()),
                started_at=datetime.now(timezone.utc),
                completed=True,
            )
        )

        count = await test_database.fetch_val(
            sa.select(sa.func.count()).select_from(playback_sessions).where(playback_sessions.c.completed.is_(True))
        )
        assert count == 1


class TestTranscodingJobs:
    """Tests for transcoding job management."""

    @pytest.mark.asyncio
    async def test_create_transcoding_job(self, test_database, sample_pending_video):
        """Test creating a transcoding job."""
        video_id = sample_pending_video["id"]
        now = datetime.now(timezone.utc)

        job_id = await test_database.execute(
            transcoding_jobs.insert().values(
                video_id=video_id,
                worker_id="test-worker",
                current_step="probe",
                progress_percent=0,
                started_at=now,
                last_checkpoint=now,
                attempt_number=1,
                max_attempts=3,
            )
        )

        job = await test_database.fetch_one(transcoding_jobs.select().where(transcoding_jobs.c.id == job_id))
        assert job["video_id"] == video_id
        assert job["current_step"] == "probe"

    @pytest.mark.asyncio
    async def test_update_job_progress(self, test_database, sample_pending_video):
        """Test updating job progress."""
        video_id = sample_pending_video["id"]
        now = datetime.now(timezone.utc)

        job_id = await test_database.execute(
            transcoding_jobs.insert().values(
                video_id=video_id,
                worker_id="test-worker",
                started_at=now,
                last_checkpoint=now,
            )
        )

        await test_database.execute(
            transcoding_jobs.update()
            .where(transcoding_jobs.c.id == job_id)
            .values(
                current_step="transcode",
                progress_percent=50,
            )
        )

        job = await test_database.fetch_one(transcoding_jobs.select().where(transcoding_jobs.c.id == job_id))
        assert job["progress_percent"] == 50

    @pytest.mark.asyncio
    async def test_create_quality_progress(self, test_database, sample_pending_video):
        """Test creating quality progress records."""
        video_id = sample_pending_video["id"]
        now = datetime.now(timezone.utc)

        job_id = await test_database.execute(
            transcoding_jobs.insert().values(
                video_id=video_id,
                worker_id="test-worker",
                started_at=now,
                last_checkpoint=now,
            )
        )

        # Create progress for multiple qualities
        for quality_name in ["1080p", "720p", "480p"]:
            await test_database.execute(
                quality_progress.insert().values(
                    job_id=job_id,
                    quality=quality_name,
                    status="pending",
                    progress_percent=0,
                )
            )

        result = await test_database.fetch_all(quality_progress.select().where(quality_progress.c.job_id == job_id))
        assert len(result) == 3

    @pytest.mark.asyncio
    async def test_create_or_reset_job_creates_new(self, test_database, sample_pending_video, monkeypatch):
        """Test create_or_reset_transcoding_job creates a new job when none exists."""
        import api.admin
        import api.database
        from api.admin import create_or_reset_transcoding_job

        # Patch the database reference in both modules (db_retry imports from api.database)
        monkeypatch.setattr(api.admin, "database", test_database)
        monkeypatch.setattr(api.database, "database", test_database)

        video_id = sample_pending_video["id"]

        # Verify no job exists
        existing = await test_database.fetch_one(
            transcoding_jobs.select().where(transcoding_jobs.c.video_id == video_id)
        )
        assert existing is None

        # Create job using helper
        await create_or_reset_transcoding_job(video_id)

        # Verify job was created with correct values
        job = await test_database.fetch_one(transcoding_jobs.select().where(transcoding_jobs.c.video_id == video_id))
        assert job is not None
        assert job["video_id"] == video_id
        assert job["current_step"] == "pending"
        assert job["progress_percent"] == 0
        assert job["attempt_number"] == 1
        assert job["max_attempts"] == 3

    @pytest.mark.asyncio
    async def test_create_or_reset_job_resets_existing(self, test_database, sample_pending_video, monkeypatch):
        """Test create_or_reset_transcoding_job resets an existing job."""
        import api.admin
        import api.database
        from api.admin import create_or_reset_transcoding_job

        # Patch the database reference in both modules (db_retry imports from api.database)
        monkeypatch.setattr(api.admin, "database", test_database)
        monkeypatch.setattr(api.database, "database", test_database)

        video_id = sample_pending_video["id"]
        now = datetime.now(timezone.utc)

        # Create an existing job with progress
        await test_database.execute(
            transcoding_jobs.insert().values(
                video_id=video_id,
                worker_id="test-worker",
                current_step="transcode",
                progress_percent=75,
                attempt_number=1,
                max_attempts=3,
                claimed_at=now,
                claim_expires_at=now,
                started_at=now,
                last_error="Previous error",
            )
        )

        # Reset using helper (should handle conflict)
        await create_or_reset_transcoding_job(video_id)

        # Verify job was reset
        job = await test_database.fetch_one(transcoding_jobs.select().where(transcoding_jobs.c.video_id == video_id))
        assert job["current_step"] == "pending"
        assert job["progress_percent"] == 0
        assert job["attempt_number"] == 2  # Incremented
        assert job["worker_id"] is None
        assert job["claimed_at"] is None
        assert job["claim_expires_at"] is None
        assert job["started_at"] is None
        assert job["completed_at"] is None
        assert job["last_error"] is None

    @pytest.mark.asyncio
    async def test_create_or_reset_job_increments_attempt(self, test_database, sample_pending_video, monkeypatch):
        """Test that attempt_number increments correctly on each reset."""
        import api.admin
        import api.database
        from api.admin import create_or_reset_transcoding_job

        # Patch the database reference in both modules (db_retry imports from api.database)
        monkeypatch.setattr(api.admin, "database", test_database)
        monkeypatch.setattr(api.database, "database", test_database)

        video_id = sample_pending_video["id"]

        # Create initial job
        await create_or_reset_transcoding_job(video_id)
        job = await test_database.fetch_one(transcoding_jobs.select().where(transcoding_jobs.c.video_id == video_id))
        assert job["attempt_number"] == 1

        # Reset again
        await create_or_reset_transcoding_job(video_id)
        job = await test_database.fetch_one(transcoding_jobs.select().where(transcoding_jobs.c.video_id == video_id))
        assert job["attempt_number"] == 2

        # Reset once more
        await create_or_reset_transcoding_job(video_id)
        job = await test_database.fetch_one(transcoding_jobs.select().where(transcoding_jobs.c.video_id == video_id))
        assert job["attempt_number"] == 3


class TestArchivedVideos:
    """Tests for archived (soft-deleted) video management."""

    @pytest.mark.asyncio
    async def test_list_archived_videos(self, test_database, sample_category):
        """Test listing archived videos."""
        now = datetime.now(timezone.utc)

        # Create some archived videos
        for i in range(3):
            await test_database.execute(
                videos.insert().values(
                    title=f"Archived Video {i}",
                    slug=f"archived-{i}",
                    status=VideoStatus.READY,
                    created_at=now,
                    deleted_at=now,
                )
            )

        # Create a non-archived video
        await test_database.execute(
            videos.insert().values(
                title="Active Video",
                slug="active",
                status=VideoStatus.READY,
                created_at=now,
            )
        )

        result = await test_database.fetch_all(videos.select().where(videos.c.deleted_at.isnot(None)))
        assert len(result) == 3

    @pytest.mark.asyncio
    async def test_archived_videos_not_in_public_list(self, test_database, sample_category):
        """Test that archived videos are excluded from public listing."""
        now = datetime.now(timezone.utc)

        # Create an archived video
        await test_database.execute(
            videos.insert().values(
                title="Archived Video",
                slug="archived",
                status=VideoStatus.READY,
                created_at=now,
                deleted_at=now,
            )
        )

        # Create an active video
        await test_database.execute(
            videos.insert().values(
                title="Active Video",
                slug="active",
                status=VideoStatus.READY,
                created_at=now,
            )
        )

        # Public query excludes deleted
        result = await test_database.fetch_all(
            videos.select().where((videos.c.status == VideoStatus.READY) & (videos.c.deleted_at.is_(None)))
        )
        assert len(result) == 1
        assert result[0]["slug"] == "active"


# ============================================================================
# Security Headers Tests
# ============================================================================


class TestAdminSecurityHeaders:
    """Tests for security headers in Admin API responses."""

    def test_content_security_policy_header(self, admin_client):
        """Test that Content-Security-Policy header is present in responses."""
        response = admin_client.get("/health")
        assert "Content-Security-Policy" in response.headers
        csp = response.headers["Content-Security-Policy"]
        assert "default-src 'self'" in csp
        assert "frame-ancestors 'none'" in csp

    def test_x_frame_options_header(self, admin_client):
        """Test that X-Frame-Options header is present."""
        response = admin_client.get("/health")
        assert response.headers.get("X-Frame-Options") == "SAMEORIGIN"

    def test_x_content_type_options_header(self, admin_client):
        """Test that X-Content-Type-Options header is present."""
        response = admin_client.get("/health")
        assert response.headers.get("X-Content-Type-Options") == "nosniff"


# ============================================================================
# Worker Dashboard Tests
# ============================================================================


class TestWorkerDashboardEndpoints:
    """HTTP-level tests for worker dashboard endpoints."""

    def test_list_workers_empty(self, admin_client):
        """Test listing workers when none exist."""
        response = admin_client.get("/api/workers")
        assert response.status_code == 200
        data = response.json()
        assert data["total_count"] == 0
        assert data["workers"] == []
        assert data["active_count"] == 0
        assert data["idle_count"] == 0
        assert data["offline_count"] == 0
        assert data["disabled_count"] == 0

    @pytest.mark.asyncio
    async def test_list_workers_with_data(self, admin_client, test_database):
        """Test listing workers with sample data."""

        now = datetime.now(timezone.utc)

        # Create a sample worker
        await test_database.execute(
            workers.insert().values(
                worker_id="test-worker-001",
                worker_name="Test Worker",
                worker_type="remote",
                status="active",
                registered_at=now,
                last_heartbeat=now,
                metadata='{"capabilities": {"hwaccel_enabled": true, '
                '"hwaccel_type": "nvidia", "gpu_name": "RTX 3090"}}',
            )
        )

        response = admin_client.get("/api/workers")
        assert response.status_code == 200
        data = response.json()
        assert data["total_count"] == 1
        assert len(data["workers"]) == 1

        worker = data["workers"][0]
        assert worker["worker_id"] == "test-worker-001"
        assert worker["worker_name"] == "Test Worker"
        assert worker["hwaccel_enabled"] is True
        assert worker["hwaccel_type"] == "nvidia"
        assert worker["gpu_name"] == "RTX 3090"

    def test_list_active_jobs_empty(self, admin_client):
        """Test listing active jobs when none exist."""
        response = admin_client.get("/api/workers/active-jobs")
        assert response.status_code == 200
        data = response.json()
        assert data["total_count"] == 0
        assert data["jobs"] == []
        assert data["processing_count"] == 0
        assert data["pending_count"] == 0

    @pytest.mark.asyncio
    async def test_list_active_jobs_with_data(self, admin_client, test_database, sample_pending_video):
        """Test listing active jobs with pending video."""
        # Create transcoding job for the pending video
        await test_database.execute(
            transcoding_jobs.insert().values(
                video_id=sample_pending_video["id"],
                attempt_number=1,
                max_attempts=3,
                progress_percent=0,
            )
        )

        response = admin_client.get("/api/workers/active-jobs")
        assert response.status_code == 200
        data = response.json()
        assert data["total_count"] == 1
        assert data["pending_count"] == 1
        assert data["processing_count"] == 0

    def test_get_worker_detail_not_found(self, admin_client):
        """Test getting detail for non-existent worker."""
        response = admin_client.get("/api/workers/nonexistent-worker-id")
        assert response.status_code == 404
        assert "not found" in response.json()["detail"].lower()

    @pytest.mark.asyncio
    async def test_get_worker_detail(self, admin_client, test_database):
        """Test getting worker detail."""
        now = datetime.now(timezone.utc)

        await test_database.execute(
            workers.insert().values(
                worker_id="detail-test-worker",
                worker_name="Detail Test Worker",
                worker_type="remote",
                status="active",
                registered_at=now,
                last_heartbeat=now,
                capabilities='{"hwaccel_enabled": false}',
            )
        )

        response = admin_client.get("/api/workers/detail-test-worker")
        assert response.status_code == 200
        data = response.json()
        assert data["worker_id"] == "detail-test-worker"
        assert data["worker_name"] == "Detail Test Worker"
        assert data["jobs_completed"] == 0
        assert data["jobs_failed"] == 0

    @pytest.mark.asyncio
    async def test_disable_worker(self, admin_client, test_database):
        """Test disabling a worker."""
        now = datetime.now(timezone.utc)

        await test_database.execute(
            workers.insert().values(
                worker_id="disable-test-worker",
                worker_name="Disable Test",
                worker_type="remote",
                status="active",
                registered_at=now,
                last_heartbeat=now,
            )
        )

        response = admin_client.put("/api/workers/disable-test-worker/disable")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "ok"

        # Verify worker is disabled
        worker = await test_database.fetch_one(workers.select().where(workers.c.worker_id == "disable-test-worker"))
        assert worker["status"] == "disabled"

    @pytest.mark.asyncio
    async def test_disable_worker_already_disabled(self, admin_client, test_database):
        """Test disabling an already disabled worker fails."""
        now = datetime.now(timezone.utc)

        await test_database.execute(
            workers.insert().values(
                worker_id="already-disabled-worker",
                worker_name="Already Disabled",
                worker_type="remote",
                status="disabled",
                registered_at=now,
            )
        )

        response = admin_client.put("/api/workers/already-disabled-worker/disable")
        assert response.status_code == 400
        assert "already disabled" in response.json()["detail"].lower()

    @pytest.mark.asyncio
    async def test_enable_worker(self, admin_client, test_database):
        """Test enabling a disabled worker."""
        now = datetime.now(timezone.utc)

        await test_database.execute(
            workers.insert().values(
                worker_id="enable-test-worker",
                worker_name="Enable Test",
                worker_type="remote",
                status="disabled",
                registered_at=now,
            )
        )

        response = admin_client.put("/api/workers/enable-test-worker/enable")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "ok"

        # Verify worker is enabled (status set to 'active' by enable endpoint)
        worker = await test_database.fetch_one(workers.select().where(workers.c.worker_id == "enable-test-worker"))
        assert worker["status"] == "active"

    @pytest.mark.asyncio
    async def test_enable_worker_not_disabled(self, admin_client, test_database):
        """Test enabling a non-disabled worker fails."""
        now = datetime.now(timezone.utc)

        await test_database.execute(
            workers.insert().values(
                worker_id="not-disabled-worker",
                worker_name="Not Disabled",
                worker_type="remote",
                status="active",
                registered_at=now,
                last_heartbeat=now,
            )
        )

        response = admin_client.put("/api/workers/not-disabled-worker/enable")
        assert response.status_code == 400
        assert "not disabled" in response.json()["detail"].lower()

    @pytest.mark.asyncio
    async def test_delete_worker(self, admin_client, test_database):
        """Test deleting a worker."""
        now = datetime.now(timezone.utc)

        result = await test_database.execute(
            workers.insert().values(
                worker_id="delete-test-worker",
                worker_name="Delete Test",
                worker_type="remote",
                status="idle",
                registered_at=now,
            )
        )
        worker_db_id = result

        # Create an API key for the worker
        await test_database.execute(
            worker_api_keys.insert().values(
                worker_id=worker_db_id,
                key_hash="test-hash-value-for-testing-purposes",
                key_prefix="testpfx1",
                created_at=now,
            )
        )

        response = admin_client.delete("/api/workers/delete-test-worker")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "ok"

        # Verify worker is deleted
        worker = await test_database.fetch_one(workers.select().where(workers.c.worker_id == "delete-test-worker"))
        assert worker is None

        # Verify API key is deleted (CASCADE delete from worker deletion)
        api_key = await test_database.fetch_one(
            worker_api_keys.select().where(worker_api_keys.c.worker_id == worker_db_id)
        )
        assert api_key is None

    def test_delete_worker_not_found(self, admin_client):
        """Test deleting non-existent worker."""
        response = admin_client.delete("/api/workers/nonexistent-worker")
        assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_worker_status_determination(self, admin_client, test_database):
        """Test that worker status is correctly determined based on heartbeat."""
        from datetime import timedelta

        now = datetime.now(timezone.utc)
        old_heartbeat = now - timedelta(minutes=10)  # Old enough to be offline

        # Create an idle worker (recent heartbeat, no job)
        await test_database.execute(
            workers.insert().values(
                worker_id="idle-worker",
                worker_name="Idle Worker",
                worker_type="remote",
                status="active",
                registered_at=now,
                last_heartbeat=now,
            )
        )

        # Create an offline worker (old heartbeat)
        await test_database.execute(
            workers.insert().values(
                worker_id="offline-worker",
                worker_name="Offline Worker",
                worker_type="remote",
                status="active",
                registered_at=old_heartbeat,
                last_heartbeat=old_heartbeat,
            )
        )

        response = admin_client.get("/api/workers")
        assert response.status_code == 200
        data = response.json()

        workers_by_id = {w["worker_id"]: w for w in data["workers"]}

        assert workers_by_id["idle-worker"]["status"] == "idle"
        assert workers_by_id["offline-worker"]["status"] == "offline"
        assert data["idle_count"] >= 1
        assert data["offline_count"] >= 1


# ============================================================================
# Bulk Operations Tests (Issue #252)
# ============================================================================


class TestBulkOperationsHTTP:
    """HTTP-level tests for bulk operations."""

    @pytest.mark.asyncio
    async def test_bulk_delete_success(self, admin_client, test_database, sample_category, test_storage):
        """Test bulk delete successfully deletes multiple videos."""
        # Create multiple videos
        video_ids = []
        for i in range(3):
            now = datetime.now(timezone.utc)
            video_id = await test_database.execute(
                videos.insert().values(
                    title=f"Bulk Delete Test Video {i}",
                    slug=f"bulk-delete-test-{i}",
                    status=VideoStatus.READY,
                    created_at=now,
                )
            )
            video_ids.append(video_id)

        # Perform bulk delete
        response = admin_client.post(
            "/api/videos/bulk/delete",
            json={"video_ids": video_ids, "permanent": True},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["deleted"] == 3
        assert data["failed"] == 0
        assert data["status"] == "ok"
        assert len(data["results"]) == 3
        for result in data["results"]:
            assert result["success"] is True

    @pytest.mark.asyncio
    async def test_bulk_update_success(self, admin_client, test_database, sample_category):
        """Test bulk update successfully updates multiple videos."""
        # Create multiple videos
        video_ids = []
        for i in range(3):
            now = datetime.now(timezone.utc)
            video_id = await test_database.execute(
                videos.insert().values(
                    title=f"Bulk Update Test Video {i}",
                    slug=f"bulk-update-test-{i}",
                    status=VideoStatus.READY,
                    created_at=now,
                )
            )
            video_ids.append(video_id)

        # Perform bulk update
        response = admin_client.post(
            "/api/videos/bulk/update",
            json={"video_ids": video_ids, "category_id": sample_category["id"]},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["updated"] == 3
        assert data["failed"] == 0
        assert data["status"] == "ok"

        # Verify videos were updated
        for video_id in video_ids:
            video = await test_database.fetch_one(videos.select().where(videos.c.id == video_id))
            assert video["category_id"] == sample_category["id"]

    @pytest.mark.asyncio
    async def test_bulk_restore_success(self, admin_client, test_database, sample_category, test_storage):
        """Test bulk restore successfully restores multiple videos."""
        # Create multiple soft-deleted videos
        video_ids = []
        for i in range(3):
            now = datetime.now(timezone.utc)
            video_id = await test_database.execute(
                videos.insert().values(
                    title=f"Bulk Restore Test Video {i}",
                    slug=f"bulk-restore-test-{i}",
                    status=VideoStatus.READY,
                    created_at=now,
                    deleted_at=now,  # Soft-deleted
                )
            )
            video_ids.append(video_id)

        # Perform bulk restore
        response = admin_client.post(
            "/api/videos/bulk/restore",
            json={"video_ids": video_ids},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["restored"] == 3
        assert data["failed"] == 0
        assert data["status"] == "ok"

        # Verify videos were restored
        for video_id in video_ids:
            video = await test_database.fetch_one(videos.select().where(videos.c.id == video_id))
            assert video["deleted_at"] is None

    @pytest.mark.asyncio
    async def test_bulk_retranscode_success(self, admin_client, test_database, sample_category, test_storage):
        """Test bulk retranscode successfully queues multiple videos."""
        # Create multiple videos with source files
        video_ids = []
        for i in range(2):
            now = datetime.now(timezone.utc)
            video_id = await test_database.execute(
                videos.insert().values(
                    title=f"Bulk Retranscode Test Video {i}",
                    slug=f"bulk-retranscode-test-{i}",
                    status=VideoStatus.READY,
                    source_height=1080,
                    created_at=now,
                )
            )
            video_ids.append(video_id)

            # Create source file in uploads directory
            source_file = test_storage["uploads"] / f"{video_id}.mp4"
            source_file.write_bytes(b"fake video content")

        # Perform bulk retranscode
        response = admin_client.post(
            "/api/videos/bulk/retranscode",
            json={"video_ids": video_ids, "qualities": ["720p"]},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["queued"] == 2
        assert data["failed"] == 0
        assert data["status"] == "ok"

        # Issue #408: Videos remain READY until worker claims the job
        for video_id in video_ids:
            video = await test_database.fetch_one(videos.select().where(videos.c.id == video_id))
            assert video["status"] == VideoStatus.READY

            # Verify transcoding job was created with retranscode metadata
            job = await test_database.fetch_one(
                transcoding_jobs.select().where(transcoding_jobs.c.video_id == video_id)
            )
            assert job is not None
            assert job["retranscode_metadata"] is not None

    @pytest.mark.asyncio
    async def test_bulk_delete_partial_failure(self, admin_client, test_database, sample_category, test_storage):
        """Test bulk delete handles partial failures correctly."""
        # Create one video
        now = datetime.now(timezone.utc)
        video_id = await test_database.execute(
            videos.insert().values(
                title="Bulk Delete Partial Test",
                slug="bulk-delete-partial-test",
                status=VideoStatus.READY,
                created_at=now,
            )
        )

        # Perform bulk delete with one valid and one invalid video ID
        response = admin_client.post(
            "/api/videos/bulk/delete",
            json={"video_ids": [video_id, 99999], "permanent": True},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["deleted"] == 1
        assert data["failed"] == 1
        assert data["status"] == "partial"

        # Verify results contain both success and failure
        results_by_id = {r["video_id"]: r for r in data["results"]}
        assert results_by_id[video_id]["success"] is True
        assert results_by_id[99999]["success"] is False
        assert "not found" in results_by_id[99999]["error"].lower()


# ============================================================================
# Admin API Authentication Tests
# ============================================================================

TEST_ADMIN_API_SECRET = "test-admin-api-secret-12345"


def _sync_engine(test_db_url: str):
    """
    Open a plain synchronous engine against the test database.

    These middleware tests drive the app through TestClient, which owns its own
    event loop for the app's asyncpg pool. Reaching for that pool from the test
    body binds a coroutine to a second loop and asyncpg fails with "attached to
    a different loop", so seed rows over a synchronous connection instead.
    """
    return sa.create_engine(sync_database_url(test_db_url), isolation_level="AUTOCOMMIT")


def seed_admin_session(test_db_url: str, expires_in: timedelta = timedelta(hours=1)) -> str:
    """
    Insert a legacy admin session and return its token.

    The secret-based login endpoint that used to mint these was removed with
    issue #200, but the middleware still accepts the cookie, so tests seed one
    directly to exercise that path.
    """
    token = secrets.token_urlsafe(48)
    now = datetime.now(timezone.utc)
    engine = _sync_engine(test_db_url)
    try:
        with engine.connect() as conn:
            conn.execute(
                admin_sessions.insert().values(
                    session_token=token,
                    created_at=now,
                    expires_at=now + expires_in,
                    last_used_at=now,
                )
            )
    finally:
        engine.dispose()
    return token


def seed_user(test_db_url: str, username: str = "testuser", role: str = "admin") -> str:
    """Insert a user so the middleware sees a configured deployment."""
    user_id = str(uuid.uuid4())
    engine = _sync_engine(test_db_url)
    try:
        with engine.connect() as conn:
            conn.execute(
                users.insert().values(
                    id=user_id,
                    username=username,
                    email=f"{username}@example.com",
                    password_hash="fakehash",
                    role=role,
                    status="active",
                    created_at=datetime.now(timezone.utc),
                )
            )
    finally:
        engine.dispose()
    return user_id


class TestAdminAPIAuth:
    """Tests for Admin API authentication middleware."""

    def test_no_secret_no_users_returns_503_for_api_endpoints(self, test_storage, test_db_url, monkeypatch):
        """When ADMIN_API_SECRET is not set and no users exist, API endpoints return 503."""
        import importlib
        import sys

        from fastapi.testclient import TestClient

        import config

        monkeypatch.setattr(config, "VIDEOS_DIR", test_storage["videos"])
        monkeypatch.setattr(config, "UPLOADS_DIR", test_storage["uploads"])
        monkeypatch.setattr(config, "ARCHIVE_DIR", test_storage["archive"])
        monkeypatch.setattr(config, "DATABASE_URL", test_db_url)
        monkeypatch.setattr(config, "ADMIN_API_SECRET", "")  # Empty = not configured

        if "api.database" in sys.modules:
            reload_api_database()
        if "api.admin" in sys.modules:
            # Reset the user cache before reloading
            import api.admin

            api.admin._users_exist_cache = None
            importlib.reload(sys.modules["api.admin"])

        from api.admin import app

        with TestClient(app, raise_server_exceptions=False) as client:
            # API endpoints should return 503 (setup required)
            response = client.get("/api/categories")
            assert response.status_code == 503
            assert "Initial setup required" in response.json()["detail"]

            # But setup endpoint should be accessible
            response = client.get("/api/v1/auth/setup")
            # Should return 200 or 400 (not 503) - endpoint is accessible
            assert response.status_code != 503

    def test_no_secret_no_users_setup_endpoint_accessible(self, test_storage, test_db_url, monkeypatch):
        """When ADMIN_API_SECRET is not set and no users, setup endpoint should work."""
        import importlib
        import sys

        from fastapi.testclient import TestClient

        import config

        monkeypatch.setattr(config, "VIDEOS_DIR", test_storage["videos"])
        monkeypatch.setattr(config, "UPLOADS_DIR", test_storage["uploads"])
        monkeypatch.setattr(config, "ARCHIVE_DIR", test_storage["archive"])
        monkeypatch.setattr(config, "DATABASE_URL", test_db_url)
        monkeypatch.setattr(config, "ADMIN_API_SECRET", "")

        if "api.database" in sys.modules:
            reload_api_database()
        if "api.admin" in sys.modules:
            import api.admin

            api.admin._users_exist_cache = None
            importlib.reload(sys.modules["api.admin"])

        from api.admin import app

        with TestClient(app, raise_server_exceptions=False) as client:
            # Setup endpoint should be accessible (GET returns form/info)
            response = client.get("/api/auth/setup")
            # Should not be blocked by middleware (503)
            assert response.status_code != 503

    def test_no_secret_with_users_requires_session_auth(self, test_storage, test_db_url, monkeypatch):
        """When ADMIN_API_SECRET is not set but users exist, session auth is required."""
        import importlib
        import sys

        from fastapi.testclient import TestClient

        import config

        monkeypatch.setattr(config, "VIDEOS_DIR", test_storage["videos"])
        monkeypatch.setattr(config, "UPLOADS_DIR", test_storage["uploads"])
        monkeypatch.setattr(config, "ARCHIVE_DIR", test_storage["archive"])
        monkeypatch.setattr(config, "DATABASE_URL", test_db_url)
        monkeypatch.setattr(config, "ADMIN_API_SECRET", "")

        if "api.database" in sys.modules:
            reload_api_database()
        if "api.admin" in sys.modules:
            import api.admin

            api.admin._users_exist_cache = None
            importlib.reload(sys.modules["api.admin"])

        from api.admin import app

        # Create a user to simulate an existing deployment. This has to happen
        # over a synchronous connection - see seed_user().
        seed_user(test_db_url)

        with TestClient(app, raise_server_exceptions=False) as client:
            # Reset cache to force re-check
            api.admin._users_exist_cache = None

            # Now API endpoints should require auth (return 401, not 503)
            response = client.get("/api/categories")
            assert response.status_code == 401
            assert "Authentication required" in response.json()["detail"]

    def test_no_secret_public_auth_endpoints_accessible(self, test_storage, test_db_url, monkeypatch):
        """Public auth endpoints should be accessible without auth regardless of user state."""
        import importlib
        import sys

        from fastapi.testclient import TestClient

        import config

        monkeypatch.setattr(config, "VIDEOS_DIR", test_storage["videos"])
        monkeypatch.setattr(config, "UPLOADS_DIR", test_storage["uploads"])
        monkeypatch.setattr(config, "ARCHIVE_DIR", test_storage["archive"])
        monkeypatch.setattr(config, "DATABASE_URL", test_db_url)
        monkeypatch.setattr(config, "ADMIN_API_SECRET", "")

        if "api.database" in sys.modules:
            reload_api_database()
        if "api.admin" in sys.modules:
            import api.admin

            api.admin._users_exist_cache = None
            importlib.reload(sys.modules["api.admin"])

        from api.admin import app

        with TestClient(app, raise_server_exceptions=False) as client:
            # Public auth endpoints should always be accessible
            response = client.get("/api/auth/check")
            assert response.status_code == 200

            response = client.get("/api/auth/csrf-token")
            assert response.status_code == 200

    def test_sensitive_auth_endpoints_blocked_in_setup_mode(self, test_storage, test_db_url, monkeypatch):
        """Sensitive auth endpoints like /api/auth/users should be blocked in setup mode."""
        import importlib
        import sys

        from fastapi.testclient import TestClient

        import config

        monkeypatch.setattr(config, "VIDEOS_DIR", test_storage["videos"])
        monkeypatch.setattr(config, "UPLOADS_DIR", test_storage["uploads"])
        monkeypatch.setattr(config, "ARCHIVE_DIR", test_storage["archive"])
        monkeypatch.setattr(config, "DATABASE_URL", test_db_url)
        monkeypatch.setattr(config, "ADMIN_API_SECRET", "")

        if "api.database" in sys.modules:
            reload_api_database()
        if "api.admin" in sys.modules:
            import api.admin

            api.admin._users_exist_cache = None
            importlib.reload(sys.modules["api.admin"])

        from api.admin import app

        with TestClient(app, raise_server_exceptions=False) as client:
            # Sensitive auth endpoints should be blocked (503) when no users exist
            response = client.get("/api/auth/users")
            assert response.status_code == 503
            assert "Initial setup required" in response.json()["detail"]

            response = client.get("/api/auth/invites")
            assert response.status_code == 503

            response = client.get("/api/auth/api-keys")
            assert response.status_code == 503

    def test_auth_enabled_returns_401_without_header(self, test_storage, test_db_url, monkeypatch):
        """When ADMIN_API_SECRET is set, requests without header should return 401."""
        import importlib
        import sys

        from fastapi.testclient import TestClient

        import config

        monkeypatch.setattr(config, "VIDEOS_DIR", test_storage["videos"])
        monkeypatch.setattr(config, "UPLOADS_DIR", test_storage["uploads"])
        monkeypatch.setattr(config, "ARCHIVE_DIR", test_storage["archive"])
        monkeypatch.setattr(config, "DATABASE_URL", test_db_url)
        monkeypatch.setattr(config, "ADMIN_API_SECRET", TEST_ADMIN_API_SECRET)

        if "api.database" in sys.modules:
            reload_api_database()
        if "api.admin" in sys.modules:
            importlib.reload(sys.modules["api.admin"])

        from api.admin import app

        with TestClient(app, raise_server_exceptions=False) as client:
            response = client.get("/api/categories")
            assert response.status_code == 401
            # Message changed in #324 to support both header and cookie auth
            assert "Authentication required" in response.json()["detail"]

    def test_auth_enabled_returns_403_with_wrong_secret(self, test_storage, test_db_url, monkeypatch):
        """When ADMIN_API_SECRET is set, requests with wrong secret should return 403."""
        import importlib
        import sys

        from fastapi.testclient import TestClient

        import config

        monkeypatch.setattr(config, "VIDEOS_DIR", test_storage["videos"])
        monkeypatch.setattr(config, "UPLOADS_DIR", test_storage["uploads"])
        monkeypatch.setattr(config, "ARCHIVE_DIR", test_storage["archive"])
        monkeypatch.setattr(config, "DATABASE_URL", test_db_url)
        monkeypatch.setattr(config, "ADMIN_API_SECRET", TEST_ADMIN_API_SECRET)

        if "api.database" in sys.modules:
            reload_api_database()
        if "api.admin" in sys.modules:
            importlib.reload(sys.modules["api.admin"])

        from api.admin import app

        with TestClient(app, raise_server_exceptions=False) as client:
            response = client.get(
                "/api/categories",
                headers={"X-Admin-Secret": "wrong-secret"},
            )
            assert response.status_code == 403
            assert "Invalid admin secret" in response.json()["detail"]

    def test_auth_enabled_allows_correct_secret(self, test_storage, test_db_url, monkeypatch):
        """When ADMIN_API_SECRET is set, requests with correct secret should succeed."""
        import importlib
        import sys

        from fastapi.testclient import TestClient

        import config

        monkeypatch.setattr(config, "VIDEOS_DIR", test_storage["videos"])
        monkeypatch.setattr(config, "UPLOADS_DIR", test_storage["uploads"])
        monkeypatch.setattr(config, "ARCHIVE_DIR", test_storage["archive"])
        monkeypatch.setattr(config, "DATABASE_URL", test_db_url)
        monkeypatch.setattr(config, "ADMIN_API_SECRET", TEST_ADMIN_API_SECRET)

        if "api.database" in sys.modules:
            reload_api_database()
        if "api.admin" in sys.modules:
            importlib.reload(sys.modules["api.admin"])

        from api.admin import app

        with TestClient(app, raise_server_exceptions=True) as client:
            response = client.get(
                "/api/categories",
                headers={"X-Admin-Secret": TEST_ADMIN_API_SECRET},
            )
            assert response.status_code == 200

    def test_health_endpoint_no_auth_required(self, test_storage, test_db_url, monkeypatch):
        """Health endpoint should work without auth even when ADMIN_API_SECRET is set."""
        import importlib
        import sys

        from fastapi.testclient import TestClient

        import config

        monkeypatch.setattr(config, "VIDEOS_DIR", test_storage["videos"])
        monkeypatch.setattr(config, "UPLOADS_DIR", test_storage["uploads"])
        monkeypatch.setattr(config, "ARCHIVE_DIR", test_storage["archive"])
        monkeypatch.setattr(config, "DATABASE_URL", test_db_url)
        monkeypatch.setattr(config, "ADMIN_API_SECRET", TEST_ADMIN_API_SECRET)

        if "api.database" in sys.modules:
            reload_api_database()
        if "api.admin" in sys.modules:
            importlib.reload(sys.modules["api.admin"])

        from api.admin import app

        with TestClient(app, raise_server_exceptions=False) as client:
            # Health endpoint should work without auth
            response = client.get("/health")
            assert response.status_code in [200, 503]  # May be 503 if db unavailable

    def test_root_endpoint_no_auth_required(self, test_storage, test_db_url, monkeypatch):
        """Root HTML endpoint should work without auth even when ADMIN_API_SECRET is set."""
        import importlib
        import sys

        from fastapi.testclient import TestClient

        import config

        monkeypatch.setattr(config, "VIDEOS_DIR", test_storage["videos"])
        monkeypatch.setattr(config, "UPLOADS_DIR", test_storage["uploads"])
        monkeypatch.setattr(config, "ARCHIVE_DIR", test_storage["archive"])
        monkeypatch.setattr(config, "DATABASE_URL", test_db_url)
        monkeypatch.setattr(config, "ADMIN_API_SECRET", TEST_ADMIN_API_SECRET)

        if "api.database" in sys.modules:
            reload_api_database()
        if "api.admin" in sys.modules:
            importlib.reload(sys.modules["api.admin"])

        from api.admin import app

        with TestClient(app, raise_server_exceptions=False) as client:
            # Root endpoint should work without auth
            response = client.get("/")
            assert response.status_code == 200
            assert "text/html" in response.headers.get("content-type", "")

    def test_options_preflight_no_auth_required(self, test_storage, test_db_url, monkeypatch):
        """OPTIONS (CORS preflight) requests should work without auth."""
        import importlib
        import sys

        from fastapi.testclient import TestClient

        import config

        monkeypatch.setattr(config, "VIDEOS_DIR", test_storage["videos"])
        monkeypatch.setattr(config, "UPLOADS_DIR", test_storage["uploads"])
        monkeypatch.setattr(config, "ARCHIVE_DIR", test_storage["archive"])
        monkeypatch.setattr(config, "DATABASE_URL", test_db_url)
        monkeypatch.setattr(config, "ADMIN_API_SECRET", TEST_ADMIN_API_SECRET)

        if "api.database" in sys.modules:
            reload_api_database()
        if "api.admin" in sys.modules:
            importlib.reload(sys.modules["api.admin"])

        from api.admin import app

        with TestClient(app, raise_server_exceptions=False) as client:
            # OPTIONS preflight should work without auth header
            response = client.options("/api/categories")
            # Should return 200 (CORS middleware handles it) not 401
            assert response.status_code != 401
            assert response.status_code != 403

    def test_post_endpoint_requires_auth(self, test_storage, test_db_url, monkeypatch):
        """POST endpoints should also require auth when enabled."""
        import importlib
        import sys

        from fastapi.testclient import TestClient

        import config

        monkeypatch.setattr(config, "VIDEOS_DIR", test_storage["videos"])
        monkeypatch.setattr(config, "UPLOADS_DIR", test_storage["uploads"])
        monkeypatch.setattr(config, "ARCHIVE_DIR", test_storage["archive"])
        monkeypatch.setattr(config, "DATABASE_URL", test_db_url)
        monkeypatch.setattr(config, "ADMIN_API_SECRET", TEST_ADMIN_API_SECRET)

        if "api.database" in sys.modules:
            reload_api_database()
        if "api.admin" in sys.modules:
            importlib.reload(sys.modules["api.admin"])

        from api.admin import app

        with TestClient(app, raise_server_exceptions=False) as client:
            # POST without auth should return 401
            response = client.post(
                "/api/categories",
                json={"name": "Test", "description": "Test"},
            )
            assert response.status_code == 401

            # POST with correct auth should succeed
            response = client.post(
                "/api/categories",
                json={"name": "Test", "description": "Test"},
                headers={"X-Admin-Secret": TEST_ADMIN_API_SECRET},
            )
            assert response.status_code == 200

    def test_auth_login_endpoint_no_auth_required(self, test_storage, test_db_url, monkeypatch):
        """Auth login endpoint should be accessible without existing auth."""
        import importlib
        import sys

        from fastapi.testclient import TestClient

        import config

        monkeypatch.setattr(config, "VIDEOS_DIR", test_storage["videos"])
        monkeypatch.setattr(config, "UPLOADS_DIR", test_storage["uploads"])
        monkeypatch.setattr(config, "ARCHIVE_DIR", test_storage["archive"])
        monkeypatch.setattr(config, "DATABASE_URL", test_db_url)
        monkeypatch.setattr(config, "ADMIN_API_SECRET", TEST_ADMIN_API_SECRET)

        if "api.database" in sys.modules:
            reload_api_database()
        if "api.admin" in sys.modules:
            importlib.reload(sys.modules["api.admin"])

        from api.admin import app

        with TestClient(app, raise_server_exceptions=False) as client:
            # Auth check endpoint should be accessible without auth
            response = client.get("/api/auth/check")
            assert response.status_code == 200
            data = response.json()
            assert data["authenticated"] is False
            assert data["auth_required"] is True

    def test_header_auth_with_valid_secret(self, test_storage, test_db_url, monkeypatch):
        """A correct X-Admin-Secret header should authenticate a request."""
        import importlib
        import sys

        from fastapi.testclient import TestClient

        import config

        monkeypatch.setattr(config, "VIDEOS_DIR", test_storage["videos"])
        monkeypatch.setattr(config, "UPLOADS_DIR", test_storage["uploads"])
        monkeypatch.setattr(config, "ARCHIVE_DIR", test_storage["archive"])
        monkeypatch.setattr(config, "DATABASE_URL", test_db_url)
        monkeypatch.setattr(config, "ADMIN_API_SECRET", TEST_ADMIN_API_SECRET)

        if "api.database" in sys.modules:
            reload_api_database()
        if "api.admin" in sys.modules:
            importlib.reload(sys.modules["api.admin"])

        from api.admin import app

        with TestClient(app, raise_server_exceptions=False) as client:
            response = client.get(
                "/api/categories",
                headers={"X-Admin-Secret": TEST_ADMIN_API_SECRET},
            )
            assert response.status_code == 200

    def test_header_auth_with_invalid_secret(self, test_storage, test_db_url, monkeypatch):
        """A wrong X-Admin-Secret header should be rejected with 403."""
        import importlib
        import sys

        from fastapi.testclient import TestClient

        import config

        monkeypatch.setattr(config, "VIDEOS_DIR", test_storage["videos"])
        monkeypatch.setattr(config, "UPLOADS_DIR", test_storage["uploads"])
        monkeypatch.setattr(config, "ARCHIVE_DIR", test_storage["archive"])
        monkeypatch.setattr(config, "DATABASE_URL", test_db_url)
        monkeypatch.setattr(config, "ADMIN_API_SECRET", TEST_ADMIN_API_SECRET)

        if "api.database" in sys.modules:
            reload_api_database()
        if "api.admin" in sys.modules:
            importlib.reload(sys.modules["api.admin"])

        from api.admin import app

        with TestClient(app, raise_server_exceptions=False) as client:
            response = client.get(
                "/api/categories",
                headers={"X-Admin-Secret": "wrong-secret"},
            )
            assert response.status_code == 403
            assert response.json()["detail"] == "Invalid admin secret"

    def test_session_cookie_auth(self, test_storage, test_db_url, monkeypatch):
        """Session cookie should authenticate subsequent requests."""
        import importlib
        import sys

        from fastapi.testclient import TestClient

        import config

        monkeypatch.setattr(config, "VIDEOS_DIR", test_storage["videos"])
        monkeypatch.setattr(config, "UPLOADS_DIR", test_storage["uploads"])
        monkeypatch.setattr(config, "ARCHIVE_DIR", test_storage["archive"])
        monkeypatch.setattr(config, "DATABASE_URL", test_db_url)
        monkeypatch.setattr(config, "ADMIN_API_SECRET", TEST_ADMIN_API_SECRET)

        if "api.database" in sys.modules:
            reload_api_database()
        if "api.admin" in sys.modules:
            importlib.reload(sys.modules["api.admin"])

        from api.admin import app

        session_token = seed_admin_session(test_db_url)

        with TestClient(app, raise_server_exceptions=False) as client:
            response = client.get(
                "/api/categories",
                cookies={"vlog_admin_session": session_token},
            )
            assert response.status_code == 200

    def test_expired_session_cookie_rejected(self, test_storage, test_db_url, monkeypatch):
        """An expired session cookie should not authenticate."""
        import importlib
        import sys

        from fastapi.testclient import TestClient

        import config

        monkeypatch.setattr(config, "VIDEOS_DIR", test_storage["videos"])
        monkeypatch.setattr(config, "UPLOADS_DIR", test_storage["uploads"])
        monkeypatch.setattr(config, "ARCHIVE_DIR", test_storage["archive"])
        monkeypatch.setattr(config, "DATABASE_URL", test_db_url)
        monkeypatch.setattr(config, "ADMIN_API_SECRET", TEST_ADMIN_API_SECRET)

        if "api.database" in sys.modules:
            reload_api_database()
        if "api.admin" in sys.modules:
            importlib.reload(sys.modules["api.admin"])

        from api.admin import app

        session_token = seed_admin_session(test_db_url, expires_in=timedelta(hours=-1))

        with TestClient(app, raise_server_exceptions=False) as client:
            response = client.get(
                "/api/categories",
                cookies={"vlog_admin_session": session_token},
            )
            assert response.status_code == 401

    def test_auth_legacy_logout(self, test_storage, test_db_url, monkeypatch):
        """Legacy logout should invalidate the admin session."""
        import importlib
        import sys

        from fastapi.testclient import TestClient

        import config

        monkeypatch.setattr(config, "VIDEOS_DIR", test_storage["videos"])
        monkeypatch.setattr(config, "UPLOADS_DIR", test_storage["uploads"])
        monkeypatch.setattr(config, "ARCHIVE_DIR", test_storage["archive"])
        monkeypatch.setattr(config, "DATABASE_URL", test_db_url)
        monkeypatch.setattr(config, "ADMIN_API_SECRET", TEST_ADMIN_API_SECRET)

        if "api.database" in sys.modules:
            reload_api_database()
        if "api.admin" in sys.modules:
            importlib.reload(sys.modules["api.admin"])

        from api.admin import app

        session_token = seed_admin_session(test_db_url)

        with TestClient(app, raise_server_exceptions=False) as client:
            cookies = {"vlog_admin_session": session_token}

            # The session works before logging out
            assert client.get("/api/categories", cookies=cookies).status_code == 200

            # Cookie-authenticated writes need a CSRF token
            csrf = client.get("/api/v1/auth/csrf-token", cookies=cookies).json()["csrf_token"]
            logout = client.post(
                "/api/v1/auth/legacy-logout",
                cookies=cookies,
                headers={"X-CSRF-Token": csrf},
            )
            assert logout.status_code == 200

            # ...and stops working afterwards, even with the cookie still set
            assert client.get("/api/categories", cookies=cookies).status_code == 401


    def test_db_error_fails_closed_requires_auth(self, test_storage, test_db_url, monkeypatch):
        """When database errors occur in _check_users_exist, it should fail closed (require auth)."""
        import importlib
        import sys
        from unittest.mock import AsyncMock, patch

        from fastapi.testclient import TestClient

        import config

        monkeypatch.setattr(config, "VIDEOS_DIR", test_storage["videos"])
        monkeypatch.setattr(config, "UPLOADS_DIR", test_storage["uploads"])
        monkeypatch.setattr(config, "ARCHIVE_DIR", test_storage["archive"])
        monkeypatch.setattr(config, "DATABASE_URL", test_db_url)
        monkeypatch.setattr(config, "ADMIN_API_SECRET", "")

        if "api.database" in sys.modules:
            reload_api_database()
        if "api.admin" in sys.modules:
            import api.admin

            api.admin._users_exist_cache = None
            importlib.reload(sys.modules["api.admin"])

        from api.admin import app

        # Mock the database to raise an exception
        async def mock_fetch_val_error(*args, **kwargs):
            raise Exception("Database connection failed")

        with TestClient(app, raise_server_exceptions=False) as client:
            # Patch the database fetch_val to simulate DB error
            with patch("api.admin.database.fetch_val", new=AsyncMock(side_effect=Exception("DB error"))):
                # Reset cache to force the check
                import api.admin

                api.admin._users_exist_cache = None

                # When DB fails, should require auth (401) not allow setup (503)
                response = client.get("/api/categories")
                # Should get 401 (auth required) because fail-closed returns True (users exist)
                assert response.status_code == 401
                assert "Authentication required" in response.json()["detail"]


class TestCSRFProtection:
    """Tests for CSRF protection in Admin API."""

    def test_csrf_token_endpoint(self, test_storage, test_db_url, monkeypatch):
        """CSRF token endpoint should return token for authenticated sessions."""
        import importlib
        import sys

        from fastapi.testclient import TestClient

        import config

        monkeypatch.setattr(config, "VIDEOS_DIR", test_storage["videos"])
        monkeypatch.setattr(config, "UPLOADS_DIR", test_storage["uploads"])
        monkeypatch.setattr(config, "ARCHIVE_DIR", test_storage["archive"])
        monkeypatch.setattr(config, "DATABASE_URL", test_db_url)
        monkeypatch.setattr(config, "ADMIN_API_SECRET", TEST_ADMIN_API_SECRET)

        if "api.database" in sys.modules:
            reload_api_database()
        if "api.admin" in sys.modules:
            importlib.reload(sys.modules["api.admin"])

        from api.admin import app

        # The secret-based login endpoint was removed with issue #200, so seed
        # the admin session the middleware still accepts.
        session_token = seed_admin_session(test_db_url)

        with TestClient(app, raise_server_exceptions=False) as client:

            # Get CSRF token
            csrf_response = client.get(
                "/api/auth/csrf-token",
                cookies={"vlog_admin_session": session_token},
            )
            assert csrf_response.status_code == 200
            data = csrf_response.json()
            assert "csrf_token" in data
            assert len(data["csrf_token"]) == 64  # SHA256 hex is 64 chars
            assert data["required"] is True

    def test_csrf_token_requires_auth(self, test_storage, test_db_url, monkeypatch):
        """CSRF token endpoint should return 401 without authentication."""
        import importlib
        import sys

        from fastapi.testclient import TestClient

        import config

        monkeypatch.setattr(config, "VIDEOS_DIR", test_storage["videos"])
        monkeypatch.setattr(config, "UPLOADS_DIR", test_storage["uploads"])
        monkeypatch.setattr(config, "ARCHIVE_DIR", test_storage["archive"])
        monkeypatch.setattr(config, "DATABASE_URL", test_db_url)
        monkeypatch.setattr(config, "ADMIN_API_SECRET", TEST_ADMIN_API_SECRET)

        if "api.database" in sys.modules:
            reload_api_database()
        if "api.admin" in sys.modules:
            importlib.reload(sys.modules["api.admin"])

        from api.admin import app

        with TestClient(app, raise_server_exceptions=False) as client:
            # Without auth, should get 401
            response = client.get("/api/auth/csrf-token")
            assert response.status_code == 401

    def test_post_without_csrf_fails(self, test_storage, test_db_url, monkeypatch):
        """POST request with session cookie but no CSRF token should return 403."""
        import importlib
        import sys

        from fastapi.testclient import TestClient

        import config

        monkeypatch.setattr(config, "VIDEOS_DIR", test_storage["videos"])
        monkeypatch.setattr(config, "UPLOADS_DIR", test_storage["uploads"])
        monkeypatch.setattr(config, "ARCHIVE_DIR", test_storage["archive"])
        monkeypatch.setattr(config, "DATABASE_URL", test_db_url)
        monkeypatch.setattr(config, "ADMIN_API_SECRET", TEST_ADMIN_API_SECRET)

        if "api.database" in sys.modules:
            reload_api_database()
        if "api.admin" in sys.modules:
            importlib.reload(sys.modules["api.admin"])

        from api.admin import app

        # The secret-based login endpoint was removed with issue #200, so seed
        # the admin session the middleware still accepts.
        session_token = seed_admin_session(test_db_url)

        with TestClient(app, raise_server_exceptions=False) as client:

            # POST without CSRF token should fail
            response = client.post(
                "/api/categories",
                json={"name": "Test Category"},
                cookies={"vlog_admin_session": session_token},
            )
            assert response.status_code == 403
            assert "CSRF" in response.json()["detail"]

    def test_post_with_valid_csrf_succeeds(self, test_storage, test_db_url, monkeypatch):
        """POST request with session cookie and valid CSRF token should succeed."""
        import importlib
        import sys

        from fastapi.testclient import TestClient

        import config

        monkeypatch.setattr(config, "VIDEOS_DIR", test_storage["videos"])
        monkeypatch.setattr(config, "UPLOADS_DIR", test_storage["uploads"])
        monkeypatch.setattr(config, "ARCHIVE_DIR", test_storage["archive"])
        monkeypatch.setattr(config, "DATABASE_URL", test_db_url)
        monkeypatch.setattr(config, "ADMIN_API_SECRET", TEST_ADMIN_API_SECRET)

        if "api.database" in sys.modules:
            reload_api_database()
        if "api.admin" in sys.modules:
            importlib.reload(sys.modules["api.admin"])

        from api.admin import app

        # The secret-based login endpoint was removed with issue #200, so seed
        # the admin session the middleware still accepts.
        session_token = seed_admin_session(test_db_url)

        with TestClient(app, raise_server_exceptions=False) as client:

            # Get CSRF token
            csrf_response = client.get(
                "/api/auth/csrf-token",
                cookies={"vlog_admin_session": session_token},
            )
            csrf_token = csrf_response.json()["csrf_token"]

            # POST with CSRF token should succeed
            response = client.post(
                "/api/categories",
                json={"name": "Test Category"},
                cookies={"vlog_admin_session": session_token},
                headers={"X-CSRF-Token": csrf_token},
            )
            assert response.status_code == 200

    def test_post_with_wrong_csrf_fails(self, test_storage, test_db_url, monkeypatch):
        """POST request with wrong CSRF token should return 403."""
        import importlib
        import sys

        from fastapi.testclient import TestClient

        import config

        monkeypatch.setattr(config, "VIDEOS_DIR", test_storage["videos"])
        monkeypatch.setattr(config, "UPLOADS_DIR", test_storage["uploads"])
        monkeypatch.setattr(config, "ARCHIVE_DIR", test_storage["archive"])
        monkeypatch.setattr(config, "DATABASE_URL", test_db_url)
        monkeypatch.setattr(config, "ADMIN_API_SECRET", TEST_ADMIN_API_SECRET)

        if "api.database" in sys.modules:
            reload_api_database()
        if "api.admin" in sys.modules:
            importlib.reload(sys.modules["api.admin"])

        from api.admin import app

        # The secret-based login endpoint was removed with issue #200, so seed
        # the admin session the middleware still accepts.
        session_token = seed_admin_session(test_db_url)

        with TestClient(app, raise_server_exceptions=False) as client:

            # POST with wrong CSRF token should fail
            response = client.post(
                "/api/categories",
                json={"name": "Test Category"},
                cookies={"vlog_admin_session": session_token},
                headers={"X-CSRF-Token": "wrong-csrf-token"},
            )
            assert response.status_code == 403
            assert "CSRF" in response.json()["detail"]

    def test_get_without_csrf_succeeds(self, test_storage, test_db_url, monkeypatch):
        """GET request with session cookie should succeed without CSRF token."""
        import importlib
        import sys

        from fastapi.testclient import TestClient

        import config

        monkeypatch.setattr(config, "VIDEOS_DIR", test_storage["videos"])
        monkeypatch.setattr(config, "UPLOADS_DIR", test_storage["uploads"])
        monkeypatch.setattr(config, "ARCHIVE_DIR", test_storage["archive"])
        monkeypatch.setattr(config, "DATABASE_URL", test_db_url)
        monkeypatch.setattr(config, "ADMIN_API_SECRET", TEST_ADMIN_API_SECRET)

        if "api.database" in sys.modules:
            reload_api_database()
        if "api.admin" in sys.modules:
            importlib.reload(sys.modules["api.admin"])

        from api.admin import app

        # The secret-based login endpoint was removed with issue #200, so seed
        # the admin session the middleware still accepts.
        session_token = seed_admin_session(test_db_url)

        with TestClient(app, raise_server_exceptions=False) as client:

            # GET without CSRF should succeed (CSRF not required for GET)
            response = client.get(
                "/api/categories",
                cookies={"vlog_admin_session": session_token},
            )
            assert response.status_code == 200

    def test_header_auth_bypasses_csrf(self, test_storage, test_db_url, monkeypatch):
        """POST with X-Admin-Secret header should not require CSRF token."""
        import importlib
        import sys

        from fastapi.testclient import TestClient

        import config

        monkeypatch.setattr(config, "VIDEOS_DIR", test_storage["videos"])
        monkeypatch.setattr(config, "UPLOADS_DIR", test_storage["uploads"])
        monkeypatch.setattr(config, "ARCHIVE_DIR", test_storage["archive"])
        monkeypatch.setattr(config, "DATABASE_URL", test_db_url)
        monkeypatch.setattr(config, "ADMIN_API_SECRET", TEST_ADMIN_API_SECRET)

        if "api.database" in sys.modules:
            reload_api_database()
        if "api.admin" in sys.modules:
            importlib.reload(sys.modules["api.admin"])

        from api.admin import app

        with TestClient(app, raise_server_exceptions=False) as client:
            # POST with X-Admin-Secret header should succeed without CSRF
            response = client.post(
                "/api/categories",
                json={"name": "Test Category"},
                headers={"X-Admin-Secret": TEST_ADMIN_API_SECRET},
            )
            assert response.status_code == 200

    def test_delete_without_csrf_fails(self, test_storage, test_db_url, monkeypatch):
        """DELETE request with session cookie but no CSRF token should return 403."""
        import importlib
        import sys

        from fastapi.testclient import TestClient

        import config

        monkeypatch.setattr(config, "VIDEOS_DIR", test_storage["videos"])
        monkeypatch.setattr(config, "UPLOADS_DIR", test_storage["uploads"])
        monkeypatch.setattr(config, "ARCHIVE_DIR", test_storage["archive"])
        monkeypatch.setattr(config, "DATABASE_URL", test_db_url)
        monkeypatch.setattr(config, "ADMIN_API_SECRET", TEST_ADMIN_API_SECRET)

        if "api.database" in sys.modules:
            reload_api_database()
        if "api.admin" in sys.modules:
            importlib.reload(sys.modules["api.admin"])

        from api.admin import app

        # The secret-based login endpoint was removed with issue #200, so seed
        # the admin session the middleware still accepts.
        session_token = seed_admin_session(test_db_url)

        with TestClient(app, raise_server_exceptions=False) as client:

            # DELETE without CSRF token should fail
            response = client.delete(
                "/api/categories/999",
                cookies={"vlog_admin_session": session_token},
            )
            assert response.status_code == 403
            assert "CSRF" in response.json()["detail"]

    def test_put_without_csrf_fails(self, test_storage, test_db_url, monkeypatch):
        """PUT request with session cookie but no CSRF token should return 403."""
        import importlib
        import sys

        from fastapi.testclient import TestClient

        import config

        monkeypatch.setattr(config, "VIDEOS_DIR", test_storage["videos"])
        monkeypatch.setattr(config, "UPLOADS_DIR", test_storage["uploads"])
        monkeypatch.setattr(config, "ARCHIVE_DIR", test_storage["archive"])
        monkeypatch.setattr(config, "DATABASE_URL", test_db_url)
        monkeypatch.setattr(config, "ADMIN_API_SECRET", TEST_ADMIN_API_SECRET)

        if "api.database" in sys.modules:
            reload_api_database()
        if "api.admin" in sys.modules:
            importlib.reload(sys.modules["api.admin"])

        from api.admin import app

        # The secret-based login endpoint was removed with issue #200, so seed
        # the admin session the middleware still accepts.
        session_token = seed_admin_session(test_db_url)

        with TestClient(app, raise_server_exceptions=False) as client:

            # PUT without CSRF token should fail
            response = client.put(
                "/api/videos/999",
                json={"title": "Test"},
                cookies={"vlog_admin_session": session_token},
            )
            assert response.status_code == 403
            assert "CSRF" in response.json()["detail"]

    def test_csrf_token_is_consistent_for_session(self, test_storage, test_db_url, monkeypatch):
        """Same session should always generate the same CSRF token."""
        import importlib
        import sys

        from fastapi.testclient import TestClient

        import config

        monkeypatch.setattr(config, "VIDEOS_DIR", test_storage["videos"])
        monkeypatch.setattr(config, "UPLOADS_DIR", test_storage["uploads"])
        monkeypatch.setattr(config, "ARCHIVE_DIR", test_storage["archive"])
        monkeypatch.setattr(config, "DATABASE_URL", test_db_url)
        monkeypatch.setattr(config, "ADMIN_API_SECRET", TEST_ADMIN_API_SECRET)

        if "api.database" in sys.modules:
            reload_api_database()
        if "api.admin" in sys.modules:
            importlib.reload(sys.modules["api.admin"])

        from api.admin import app

        session_token = seed_admin_session(test_db_url)

        with TestClient(app, raise_server_exceptions=False) as client:

            # Get CSRF token multiple times
            csrf_response1 = client.get(
                "/api/auth/csrf-token",
                cookies={"vlog_admin_session": session_token},
            )
            csrf_token1 = csrf_response1.json()["csrf_token"]

            csrf_response2 = client.get(
                "/api/auth/csrf-token",
                cookies={"vlog_admin_session": session_token},
            )
            csrf_token2 = csrf_response2.json()["csrf_token"]

            # Tokens should be identical for the same session
            assert csrf_token1 == csrf_token2
            assert len(csrf_token1) == 64

    def test_csrf_token_differs_between_sessions(self, test_storage, test_db_url, monkeypatch):
        """Different sessions should have different CSRF tokens."""
        import importlib
        import sys

        from fastapi.testclient import TestClient

        import config

        monkeypatch.setattr(config, "VIDEOS_DIR", test_storage["videos"])
        monkeypatch.setattr(config, "UPLOADS_DIR", test_storage["uploads"])
        monkeypatch.setattr(config, "ARCHIVE_DIR", test_storage["archive"])
        monkeypatch.setattr(config, "DATABASE_URL", test_db_url)
        monkeypatch.setattr(config, "ADMIN_API_SECRET", TEST_ADMIN_API_SECRET)

        if "api.database" in sys.modules:
            reload_api_database()
        if "api.admin" in sys.modules:
            importlib.reload(sys.modules["api.admin"])

        from api.admin import app

        # Two independent sessions rather than a login/logout/login cycle - the
        # secret-based login endpoint was removed with issue #200.
        session_token1 = seed_admin_session(test_db_url)
        session_token2 = seed_admin_session(test_db_url)

        with TestClient(app, raise_server_exceptions=False) as client:
            csrf_response1 = client.get(
                "/api/auth/csrf-token",
                cookies={"vlog_admin_session": session_token1},
            )
            csrf_token1 = csrf_response1.json()["csrf_token"]

            csrf_response2 = client.get(
                "/api/auth/csrf-token",
                cookies={"vlog_admin_session": session_token2},
            )
            csrf_token2 = csrf_response2.json()["csrf_token"]

            # Session tokens should be different
            assert session_token1 != session_token2
            # CSRF tokens should also be different
            assert csrf_token1 != csrf_token2

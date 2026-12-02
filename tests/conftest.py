import os
os.environ["DATABASE_URL"] = "sqlite:///./test_findship.db"
os.environ["JWT_SECRET"] = "test-secret-that-is-long-enough-for-tests-123456"
os.environ["APP_ENV"] = "test"

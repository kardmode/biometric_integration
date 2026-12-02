__version__ = "0.0.1"
PATCH_ERROR = None


def _patch_hrms():
	try:
		from biometric_integration.biometric_integration.overrides import apply_hrms_patches
		apply_hrms_patches()
	except Exception as exc:
		# nothing can be logged this early (no database yet); the daily attendance check reports it
		global PATCH_ERROR
		PATCH_ERROR = f"{type(exc).__name__}: {exc}"


_patch_hrms()

"""ComfyUI Doctor custom_nodes entrypoint."""

import os

if __package__:
    from .doctor import register_routes
    from .doctor.protected_runtime import install_runtime_patches
else:
    from doctor import register_routes
    from doctor.protected_runtime import install_runtime_patches

NODE_CLASS_MAPPINGS = {}
NODE_DISPLAY_NAME_MAPPINGS = {}

WEB_DIRECTORY = "./web"

if not os.environ.get("COMFYUI_DOCTOR_SKIP_REGISTER_ROUTES"):
    register_routes()

if not os.environ.get("COMFYUI_DOCTOR_SKIP_RUNTIME_PATCH"):
    install_runtime_patches()

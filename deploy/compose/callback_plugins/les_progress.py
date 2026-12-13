"""Report completed Ansible tasks without exposing task results."""
import json

from ansible.plugins.callback import CallbackBase


class CallbackModule(CallbackBase):
    CALLBACK_VERSION = 2.0
    CALLBACK_TYPE = 'aggregate'
    CALLBACK_NAME = 'les_progress'
    CALLBACK_NEEDS_ENABLED = True

    def completed(self, result):
        self._display.display('LES_TASK_COMPLETED ' + json.dumps(result._task.get_name()))

    v2_runner_on_ok = completed
    v2_runner_on_skipped = completed

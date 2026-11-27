# Copyright (c) 2014-present PlatformIO <contact@platformio.org>
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#    http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Run the bundled installer with temporary files rooted at the repository."""
import runpy
from pathlib import Path


def main():
    root = Path(__file__).resolve().parent
    installer = runpy.run_path(str(root / "tools/bootstrap/get-platformio.py"))
    installer["main"](str(root))


if __name__ == "__main__":
    main()

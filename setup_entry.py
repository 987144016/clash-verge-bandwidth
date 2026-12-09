from pathlib import Path
import sys

import companion
import windows_install


if __name__ == '__main__':
    if Path(sys.executable).name.casefold() == windows_install.HELPER.casefold():
        companion.main()
    else:
        windows_install.open_setup()

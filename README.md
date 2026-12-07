# FDWH Collection Viewer

A GUI application for browsing and viewing images from the FDWH collection.

## Prerequisites

- Python 3.x
- Tkinter (usually comes with Python, but may need to be installed separately on some Linux distributions)

## Installation

1. Clone the repository.
2. Install the required dependencies:

```bash
pip install -r requirements.txt
```

## Running the Application

You can run the application directly from the source:

```bash
python main.py
```

## Building the Executable

The application is bundled into a standalone executable using PyInstaller. To build it, run:

```bash
python setup.py
```

### Build Details:
- **Tool**: PyInstaller
- **Output**: A single executable file in the `dist/` directory.
- **Configuration**: The build process is defined in `setup.py` and `FDWH Collection Viewer.spec`.
- **Features**:
    - Bundled as a windowed application (no console).
    - Includes `config.py` and `config_dialog.py` as data files.
    - Uses `icon.ico` as the application icon.

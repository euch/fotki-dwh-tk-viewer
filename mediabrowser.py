import io
import json
import os
import subprocess
import threading
import tkinter as tk
from tkinter import ttk, scrolledtext, Menu, messagebox

import psycopg2
from PIL import Image, ImageTk
from psycopg2 import OperationalError

from config import Config
from config_dialog import ConfigDialog


class MediaBrowser:
    def __init__(self, root):
        self.root = root
        self.root.title("Media Browser")
        self.root.geometry("1600x900")

        self.config = Config()
        self.conn = None

        self.current_offset = 0
        self.batch_size = 50
        self.batch_insert_size = 10
        self.is_loading = False
        self.has_more_data = True
        self.current_search = ""
        self.hide_no_preview = True

        self.thumbnail_cache = {}
        self.thumbnail_photos = {}

        self.load_id = 0
        self.pending_rows = []
        self.insertion_after_id = None

        # ---------- CHANGE: use directory path instead of disk label ----------
        self.current_directory = self.config.directory_path

        self.setup_ui()
        self.setup_menu()
        self.try_connect()

    # ------------------- Cancel loading operations -------------------
    def cancel_current_loading(self):
        if self.insertion_after_id:
            self.root.after_cancel(self.insertion_after_id)
            self.insertion_after_id = None
        self.pending_rows = []
        self.is_loading = False
        self.load_id += 1

    # ------------------- Query DB with stable pagination -------------------
    def load_images(self, initial_load=False):
        if self.is_loading:
            return

        if not self.ensure_connection():
            self.status_var.set("Cannot load: no database connection")
            return

        self.is_loading = True
        self.status_var.set("Loading...")

        self.load_id += 1
        current_load_id = self.load_id

        def load_in_thread():
            try:
                if not self.ensure_connection():
                    self._finish_loading(current_load_id, error=True)
                    return

                cur = self.conn.cursor()
                offset = 0 if initial_load else self.current_offset

                where_clauses = []
                params = []

                if self.current_search:
                    where_clauses.append(
                        "(latest_caption ILIKE %s OR exif::text ILIKE %s OR rel_filename ILIKE %s)"
                    )
                    search_param = f'%{self.current_search}%'
                    params.extend([search_param, search_param, search_param])

                if self.hide_no_preview:
                    where_clauses.append("preview IS NOT NULL")

                where_clause = ""
                if where_clauses:
                    where_clause = "WHERE " + " AND ".join(where_clauses)

                query = f"""
                SELECT abs_filename, rel_filename, preview, latest_caption, exif 
                FROM dm.col_images
                {where_clause}
                ORDER BY rel_filename DESC, abs_filename DESC
                LIMIT %s OFFSET %s
                """

                params.extend([self.batch_size, offset])
                cur.execute(query, params)

                rows = cur.fetchall()
                cur.close()

                has_more = len(rows) == self.batch_size

                if current_load_id == self.load_id:
                    self.root.after(0, self.update_treeview, rows, has_more, initial_load)
                else:
                    self._finish_loading(current_load_id, error=False)

            except OperationalError as e:
                self.root.after(0, lambda: self.status_var.set(f"Database error: {str(e)}"))
                self._finish_loading(current_load_id, error=True)
                self.root.after(0, self.reconnect_db)
            except Exception as e:
                self.root.after(0, lambda: self.status_var.set(f"Error: {str(e)}"))
                self._finish_loading(current_load_id, error=True)

        threading.Thread(target=load_in_thread, daemon=True).start()

    def _finish_loading(self, expected_load_id, error=False):
        if expected_load_id == self.load_id or error:
            self.root.after(0, lambda: setattr(self, 'is_loading', False))

    # ------------------- Batch insertion into TreeView -------------------
    def update_treeview(self, rows, has_more_data, initial_load):
        if self.insertion_after_id:
            self.root.after_cancel(self.insertion_after_id)
            self.insertion_after_id = None

        if initial_load:
            self.tree.delete(*self.tree.get_children())
            self.thumbnail_photos.clear()

        self.pending_rows = rows
        self.has_more_data = has_more_data
        self.is_loading = True
        self._process_next_batch()

    def _process_next_batch(self):
        if not self.pending_rows:
            self.is_loading = False
            self._update_status_text()
            return

        batch = self.pending_rows[:self.batch_insert_size]
        self.pending_rows = self.pending_rows[self.batch_insert_size:]

        for row in batch:
            self._add_treeview_item(row)

        self.insertion_after_id = self.root.after(10, self._process_next_batch)

    def _add_treeview_item(self, row):
        abs_filename, rel_filename, preview, caption, exif = row
        if self.hide_no_preview and preview is None:
            return

        thumbnail = None
        if preview:
            thumbnail = self.create_thumbnail(preview, abs_filename, exif)

        item_id = self.tree.insert('', tk.END,
                                   text='',
                                   values=(rel_filename,),
                                   iid=abs_filename)
        if thumbnail:
            self.tree.item(item_id, image=thumbnail)
            self.thumbnail_photos[abs_filename] = thumbnail

    def _update_status_text(self):
        total = len(self.tree.get_children())
        parts = [f"Loaded {total} images"]
        if self.current_search:
            parts.append(f"for '{self.current_search}'")
        if self.hide_no_preview:
            parts.append("(no previews hidden)")
        if self.has_more_data:
            parts.append("(scroll to load more)")
        self.status_var.set(" ".join(parts))

    # ------------------- Thumbnails -------------------
    def create_thumbnail(self, preview_data, abs_filename, exif_json=None, size=(30, 30)):
        if not preview_data:
            return None
        cache_key = f"{abs_filename}_{size[0]}_{size[1]}"
        if cache_key in self.thumbnail_cache:
            return self.thumbnail_cache[cache_key]

        try:
            image = Image.open(io.BytesIO(preview_data))
            if exif_json:
                image = self.apply_exif_orientation(image, exif_json)

            img_w, img_h = image.size
            ratio = min(size[0] / img_w, size[1] / img_h)
            new_w = int(img_w * ratio)
            new_h = int(img_h * ratio)
            resized = image.resize((new_w, new_h), Image.Resampling.LANCZOS)
            photo = ImageTk.PhotoImage(resized)
            self.thumbnail_cache[cache_key] = photo
            return photo
        except Exception as e:
            print(f"Thumb error: {e}")
            return None

    def apply_exif_orientation(self, image, exif_json):
        if not exif_json:
            return image
        try:
            exif = json.loads(exif_json) if isinstance(exif_json, str) else exif_json
            orientation = exif.get('Image Orientation')
            if orientation == 'Rotated 90 CW':
                return image.rotate(-90, expand=True)
            if orientation == 'Rotated 90 CCW':
                return image.rotate(90, expand=True)
            if orientation == 'Horizontal (normal)':
                return image
        except:
            pass
        return image

    # ------------------- User actions -------------------
    def on_filter_changed(self):
        self.hide_no_preview = self.hide_no_preview_var.get()
        self.reload_data()

    def start_search(self):
        self.current_search = self.search_var.get().strip()
        self.current_offset = 0
        self.has_more_data = True
        self.cancel_current_loading()
        self.tree.delete(*self.tree.get_children())
        self.thumbnail_photos.clear()
        self.load_images(initial_load=True)

    def clear_search(self):
        self.search_var.set("")
        self.current_search = ""
        self.current_offset = 0
        self.has_more_data = True
        self.cancel_current_loading()
        self.tree.delete(*self.tree.get_children())
        self.thumbnail_photos.clear()
        self.load_images(initial_load=True)

    def reload_data(self):
        self.current_offset = 0
        self.has_more_data = True
        self.cancel_current_loading()
        self.tree.delete(*self.tree.get_children())
        self.thumbnail_photos.clear()
        self.load_images(initial_load=True)
        self.status_var.set("Data reloaded")

    def clear_cache(self):
        self.thumbnail_cache.clear()
        self.thumbnail_photos.clear()
        self.status_var.set("Cache cleared")

    def load_more_data(self):
        if not self.is_loading and self.has_more_data:
            self.current_offset += self.batch_size
            self.load_images(initial_load=False)

    # ------------------- Scrolling -------------------
    def on_tree_scroll(self, *args):
        self.v_scrollbar.set(*args)
        if float(args[1]) > 0.7 and not self.is_loading and self.has_more_data:
            self.load_more_data()

    # ------------------- Database operations -------------------
    def try_connect(self):
        if self.ensure_connection():
            self.load_images(initial_load=True)
        else:
            response = messagebox.askyesno(
                "Connection Failed",
                "Failed to connect to database. Would you like to configure the connection settings?"
            )
            if response:
                self.show_config_dialog(first_time=True)
            else:
                self.status_var.set("Not connected to database. Use File → Configuration to set up connection.")

    def connect_db(self):
        try:
            if self.conn:
                try:
                    self.conn.close()
                except:
                    pass
            self.status_var.set("Connecting to database...")
            self.conn = psycopg2.connect(
                host=self.config.db_config["host"],
                port=self.config.db_config.get("port", "5432"),
                database=self.config.db_config["database"],
                user=self.config.db_config["user"],
                password=self.config.db_config["password"],
                connect_timeout=10
            )
            cur = self.conn.cursor()
            cur.execute("SELECT 1")
            cur.close()
            self.status_var.set("Connected to database")
            return True
        except OperationalError as e:
            error_msg = str(e)
            if "password authentication" in error_msg.lower():
                self.status_var.set("Authentication failed - check username/password")
            elif "connection refused" in error_msg.lower():
                self.status_var.set("Connection refused - check host/port")
            elif "does not exist" in error_msg.lower():
                self.status_var.set("Database does not exist")
            else:
                self.status_var.set(f"Database error: {error_msg[:50]}...")
            self.conn = None
            return False
        except Exception as e:
            self.status_var.set(f"Connection error: {str(e)[:50]}...")
            self.conn = None
            return False

    def ensure_connection(self):
        if self.check_connection():
            return True
        self.status_var.set("Connection lost. Reconnecting...")
        if self.connect_db():
            self.status_var.set("Reconnected to database")
            return True
        self.status_var.set("Failed to reconnect")
        return False

    def check_connection(self):
        if not self.conn:
            return False
        try:
            with self.conn.cursor() as cur:
                cur.execute("SELECT 1")
            return True
        except (OperationalError, Exception):
            return False

    def reconnect_db(self):
        if self.connect_db():
            self.reload_data()

    # ------------------- Menu, dialogs -------------------
    def setup_menu(self):
        menubar = Menu(self.root)
        self.root.config(menu=menubar)
        file_menu = Menu(menubar, tearoff=0)
        menubar.add_cascade(label="File", menu=file_menu)
        file_menu.add_command(label="Configuration", command=self.show_config_dialog)
        file_menu.add_separator()
        file_menu.add_command(label="Reconnect", command=self.reconnect_db)
        file_menu.add_separator()
        file_menu.add_command(label="Exit", command=self.root.quit)

        view_menu = Menu(menubar, tearoff=0)
        menubar.add_cascade(label="View", menu=view_menu)
        view_menu.add_command(label="Reload", command=self.reload_data)
        view_menu.add_command(label="Clear Cache", command=self.clear_cache)

    def show_config_dialog(self, first_time=False):
        dialog = ConfigDialog(self.root, self.config)
        if dialog.show():
            # ---------- UPDATE directory path after config save ----------
            self.current_directory = self.config.directory_path
            self.directory_display.config(text=self.current_directory or "(not set)")
            if self.connect_db():
                if not first_time:
                    self.reload_data()
                    messagebox.showinfo("Success", "Configuration saved and reconnected successfully!")
            else:
                if first_time:
                    self.try_connect()
                else:
                    messagebox.showwarning(
                        "Connection Failed",
                        "Configuration saved but connection failed. Check your settings."
                    )

    # ------------------- UI setup -------------------
    def setup_ui(self):
        control_frame = ttk.Frame(self.root)
        control_frame.pack(fill=tk.X, padx=10, pady=5)

        search_frame = ttk.Frame(control_frame)
        search_frame.pack(side=tk.LEFT, padx=20)

        ttk.Label(search_frame, text="Search:").pack(side=tk.LEFT)
        self.search_var = tk.StringVar()
        self.search_entry = ttk.Entry(search_frame, textvariable=self.search_var, width=40)
        self.search_entry.pack(side=tk.LEFT, padx=5)
        self.search_entry.bind('<Return>', lambda e: self.start_search())

        self.search_button = ttk.Button(search_frame, text="Search", command=self.start_search)
        self.search_button.pack(side=tk.LEFT, padx=5)

        self.clear_button = ttk.Button(search_frame, text="Clear", command=self.clear_search)
        self.clear_button.pack(side=tk.LEFT, padx=5)

        filter_frame = ttk.Frame(control_frame)
        filter_frame.pack(side=tk.LEFT, padx=20)

        self.hide_no_preview_var = tk.BooleanVar(value=self.hide_no_preview)
        self.hide_checkbox = ttk.Checkbutton(
            filter_frame,
            text="Hide images without previews",
            variable=self.hide_no_preview_var,
            command=self.on_filter_changed
        )
        self.hide_checkbox.pack(side=tk.LEFT)

        self.status_var = tk.StringVar(value="Ready")
        status_label = ttk.Label(control_frame, textvariable=self.status_var)
        status_label.pack(side=tk.LEFT, padx=0, expand=True, fill=tk.X)

        open_frame = ttk.Frame(control_frame)
        open_frame.pack(side=tk.RIGHT, padx=0)

        # ---------- Change label and display for directory ----------
        ttk.Label(open_frame, text="Directory:").pack(side=tk.LEFT, padx=0)
        self.directory_display = ttk.Label(open_frame, text=self.current_directory or "(not set)", width=30)
        self.directory_display.pack(side=tk.LEFT, padx=5)

        self.show_in_folder_button = ttk.Button(
            open_frame,
            text="Show in folder",
            command=self.open_file,
            state="disabled"
        )
        self.show_in_folder_button.pack(side=tk.LEFT, padx=5)

        self.open_in_viewer_button = ttk.Button(
            open_frame,
            text="Open in default viewer",
            command=self.open_in_default_viewer,
            state="disabled"
        )
        self.open_in_viewer_button.pack(side=tk.LEFT, padx=5)

        main_frame = ttk.Frame(self.root)
        main_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=5)

        self.main_paned = ttk.PanedWindow(main_frame, orient=tk.HORIZONTAL)
        self.main_paned.pack(fill=tk.BOTH, expand=True)

        left_panel = ttk.Frame(self.main_paned)
        self.main_paned.add(left_panel, weight=2)

        tree_container = ttk.LabelFrame(left_panel, text="File Browser")
        tree_container.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)

        tree_frame = ttk.Frame(tree_container)
        tree_frame.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)

        self.tree = ttk.Treeview(tree_frame, columns=('Filename',), show='tree headings')
        self.tree.heading('#0', text='Preview', anchor=tk.W)
        self.tree.column('#0', width=50, minwidth=50, stretch=False)
        self.tree.heading('Filename', text='Filename')
        self.tree.column('Filename', width=300, minwidth=200, stretch=True)

        self.v_scrollbar = ttk.Scrollbar(tree_frame, orient=tk.VERTICAL, command=self.tree.yview)
        self.h_scrollbar = ttk.Scrollbar(tree_frame, orient=tk.HORIZONTAL, command=self.tree.xview)
        self.tree.configure(yscrollcommand=self.on_tree_scroll, xscrollcommand=self.h_scrollbar.set)

        self.tree.grid(row=0, column=0, sticky='nsew')
        self.v_scrollbar.grid(row=0, column=1, sticky='ns')
        self.h_scrollbar.grid(row=1, column=0, sticky='ew')
        tree_frame.grid_rowconfigure(0, weight=1)
        tree_frame.grid_columnconfigure(0, weight=1)

        center_panel = ttk.Frame(self.main_paned)
        self.main_paned.add(center_panel, weight=1)

        center_vertical = ttk.PanedWindow(center_panel, orient=tk.VERTICAL)
        center_vertical.pack(fill=tk.BOTH, expand=True)

        preview_container = ttk.LabelFrame(center_vertical, text="Image Preview")
        center_vertical.add(preview_container, weight=3)

        self.preview_canvas = tk.Canvas(preview_container, background='white')
        self.preview_canvas.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        self.preview_canvas.bind('<Configure>', self.on_preview_resize)
        self.current_pil_image = None

        caption_container = ttk.LabelFrame(center_vertical, text="Caption")
        center_vertical.add(caption_container, weight=1)

        self.caption_text = scrolledtext.ScrolledText(caption_container, height=6, wrap=tk.WORD)
        self.caption_text.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

        right_panel = ttk.Frame(self.main_paned)
        self.main_paned.add(right_panel, weight=2)

        exif_container = ttk.LabelFrame(right_panel, text="EXIF Information")
        exif_container.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)

        self.exif_tree = ttk.Treeview(exif_container, columns=('Property', 'Value'), show='tree headings')
        self.exif_tree.column('#0', width=0, stretch=False)
        self.exif_tree.heading('Property', text='Property')
        self.exif_tree.heading('Value', text='Value')
        self.exif_tree.column('Property', width=200)
        self.exif_tree.column('Value', width=350)

        exif_scrollbar = ttk.Scrollbar(exif_container, orient=tk.VERTICAL, command=self.exif_tree.yview)
        self.exif_tree.configure(yscrollcommand=exif_scrollbar.set)
        self.exif_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        exif_scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        self.main_paned.sashpos(0, 500)
        self.main_paned.sashpos(1, 800)
        center_vertical.sashpos(0, 400)

        self.tree.bind('<<TreeviewSelect>>', self.on_select)

    # ------------------- File opening and preview -------------------
    def open_file(self):
        if not self.current_directory:
            self.status_var.set("Directory path not set. Please configure it in File → Configuration.")
            return
        if hasattr(self, 'selected_rel_filename') and self.selected_rel_filename:
            if os.name == 'nt':
                self.open_explorer()
            else:
                self.status_var.set(f"Not implemented for {os.name}")
        else:
            self.status_var.set("No file available")

    def open_in_default_viewer(self):
        if not self.current_directory:
            self.status_var.set("Directory path not set. Please configure it in File → Configuration.")
            return
        if hasattr(self, 'selected_rel_filename') and self.selected_rel_filename:
            file_path = os.path.join(self.current_directory, self.selected_rel_filename)
            if os.path.exists(file_path):
                try:
                    if os.name == 'nt':
                        os.startfile(file_path)
                    elif os.name == 'posix':
                        subprocess.Popen(['xdg-open', file_path])
                    else:
                        subprocess.Popen(['open', file_path])
                    self.status_var.set(f"Opened in default viewer: {file_path}")
                except Exception as e:
                    self.status_var.set(f"Error opening in viewer: {str(e)}")
            else:
                self.status_var.set(f"Path not found: {file_path}")
        else:
            self.status_var.set("No file available")

    def open_explorer(self):
        """Open Windows Explorer with the selected file highlighted."""
        if not self.current_directory:
            self.status_var.set("Directory path not set. Please configure it in File → Configuration.")
            return
        if not hasattr(self, 'selected_rel_filename') or not self.selected_rel_filename:
            self.status_var.set("No file selected")
            return

        file_path = os.path.join(self.current_directory, self.selected_rel_filename)
        if not os.path.exists(file_path):
            self.status_var.set(f"File not found: {file_path}")
            return

        # Normalize path (ensures correct backslashes on Windows)
        normalized_path = os.path.normpath(file_path)
        try:
            # Using shell=True allows explorer to properly interpret the /select argument
            subprocess.Popen(f'explorer /select,"{normalized_path}"', shell=True)
            self.status_var.set(f"Opened explorer and selected: {normalized_path}")
        except Exception as e:
            self.status_var.set(f"Error opening explorer: {str(e)}")

    def on_select(self, event):
        selection = self.tree.selection()
        if not selection:
            self.show_in_folder_button.config(state="disabled")
            self.open_in_viewer_button.config(state="disabled")
            return

        abs_filename = selection[0]
        self.show_in_folder_button.config(state="normal")
        self.open_in_viewer_button.config(state="normal")

        def load_preview():
            try:
                if not self.ensure_connection():
                    self.root.after(0, lambda: self.status_var.set("Cannot load preview: no database connection"))
                    return
                cur = self.conn.cursor()
                cur.execute("SELECT rel_filename, preview, latest_caption, exif FROM dm.col_images WHERE abs_filename = %s", (abs_filename,))
                row = cur.fetchone()
                cur.close()
                if row:
                    rel_filename, preview, caption, exif = row
                    self.selected_rel_filename = rel_filename
                    image = None
                    if preview:
                        image = Image.open(io.BytesIO(preview))
                        if exif:
                            image = self.apply_exif_orientation(image, exif)
                    self.root.after(0, self.update_preview, image, caption, abs_filename, exif)
            except Exception as e:
                self.root.after(0, lambda: self.status_var.set(f"Preview error: {e}"))

        threading.Thread(target=load_preview, daemon=True).start()

    def update_preview(self, image, caption, filename, exif):
        self.current_pil_image = image
        self.caption_text.delete(1.0, tk.END)
        self.caption_text.insert(1.0, caption or "No caption")
        self.update_exif_panel(exif)
        if image:
            self.resize_and_display_image()
        else:
            self.preview_canvas.delete("all")
            self.preview_canvas.create_text(
                self.preview_canvas.winfo_width() // 2,
                self.preview_canvas.winfo_height() // 2,
                text="No preview available",
                font=("Arial", 14)
            )
        short_name = filename.split('/')[-1] if '/' in filename else filename
        self.status_var.set(f"Preview: {short_name}")

    def on_preview_resize(self, event):
        if self.current_pil_image:
            self.resize_and_display_image()

    def resize_and_display_image(self):
        if not self.current_pil_image:
            return
        w = self.preview_canvas.winfo_width() - 20
        h = self.preview_canvas.winfo_height() - 20
        if w <= 1 or h <= 1:
            return
        img_w, img_h = self.current_pil_image.size
        ratio = min(w / img_w, h / img_h)
        if ratio < 1:
            new_w = int(img_w * ratio)
            new_h = int(img_h * ratio)
            resized = self.current_pil_image.resize((new_w, new_h), Image.Resampling.LANCZOS)
        else:
            resized = self.current_pil_image
        photo = ImageTk.PhotoImage(resized)
        self.preview_canvas.delete("all")
        x = (w - photo.width()) // 2 + 10
        y = (h - photo.height()) // 2 + 10
        self.preview_canvas.create_image(x, y, anchor=tk.NW, image=photo)
        self.preview_canvas.image = photo

    def parse_exif_data(self, exif_json):
        if not exif_json:
            return []
        try:
            exif = json.loads(exif_json) if isinstance(exif_json, str) else exif_json
            return [(key.replace('_', ' ').title(), str(value)) for key, value in exif.items() if value not in (None, '', [])]
        except Exception as e:
            print(f"Error parsing EXIF: {e}")
            return [("Parse error", str(e))]

    def update_exif_panel(self, exif_json):
        for item in self.exif_tree.get_children():
            self.exif_tree.delete(item)
        if not exif_json:
            self.exif_tree.insert('', tk.END, values=("No data", "EXIF information missing"))
            return
        for prop, value in self.parse_exif_data(exif_json):
            self.exif_tree.insert('', tk.END, values=(prop, value))
# ======================================================================================================================
#      File:  /deckboard/__main__.py
#   Project:  Deck Board
#    Author:  Jared Julien <jaredjulien@exsystems.net>
# Copyright:  (c) 2026 Jared Julien, eX Systems
# ---------------------------------------------------------------------------------------------------------------------
# Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
# documentation files (the "Software"), to deal in the Software without restriction, including without limitation the
# rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to
# permit persons to whom the Software is furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all copies or substantial portions of the
# Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE
# WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS
# OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR
# OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
# ----------------------------------------------------------------------------------------------------------------------
"""Main application entry point."""

# ======================================================================================================================
# Imports
# ----------------------------------------------------------------------------------------------------------------------
import os
import time
import yaml
import json
import threading
from PIL import Image, ImageDraw
from StreamDeck.DeviceManager import DeviceManager
from StreamDeck.ImageHelpers import PILHelper
import pygame

class StreamDeckSoundBoard:
    def __init__(self, config_path):
        with open(config_path, 'r') as f:
            self.config = yaml.safe_load(f)

        self.pages = self.config.get('pages', [])
        self.current_page = 0 # Default, might be overridden by state load

        # --- Audio State ---
        self.volume = 0.7
        self.track_volumes = {}
        self.state_file = "soundboard_state.json"

        # Load state after self.pages is populated so we can check page bounds
        self._load_state()

        self.active_playback = {}
        self.sound_cache = {}

        # --- Hardware & Cache ---
        self.deck = None
        self.image_cache = {}
        self.render_lock = threading.Lock()
        self.running = True

        # --- Input Modifiers & Chording ---
        self.stop_held = False
        self.stop_action_taken = False
        self.volume_action_taken = False
        self.held_sound_keys = set()

        # --- Volume Auto-Repeat State ---
        self.vol_down_held = False
        self.vol_up_held = False
        self.last_vol_tick = 0

        pygame.mixer.init(frequency=44100, size=-16, channels=2, buffer=512)
        pygame.mixer.set_num_channels(32)

    # --- STATE PERSISTENCE ---

    def _load_state(self):
        if os.path.exists(self.state_file):
            try:
                with open(self.state_file, 'r') as f:
                    state = json.load(f)
                    self.volume = state.get('master_volume', 0.7)
                    self.track_volumes = state.get('track_volumes', {})

                    # Safely load the saved page
                    saved_page = state.get('current_page', 0)
                    if 0 <= saved_page < len(self.pages):
                        self.current_page = saved_page

                print("Loaded saved state.")
            except Exception as e:
                print(f"Could not load state file: {e}")

    def _save_state(self):
        state = {
            'master_volume': self.volume,
            'track_volumes': self.track_volumes,
            'current_page': self.current_page
        }
        try:
            with open(self.state_file, 'w') as f:
                json.dump(state, f, indent=4)
        except Exception as e:
            print(f"Could not save state file: {e}")

    # --- MAIN STARTUP ---

    def start(self):
        streamdecks = DeviceManager().enumerate()
        if not streamdecks:
            print("No Stream Deck found. Please ensure it is plugged in.")
            return

        self.deck = streamdecks[0]
        self.deck.open()
        self.deck.reset()
        self.deck.set_brightness(80)
        self.deck.set_key_callback(self.key_change_callback)

        print(f"Connected to {self.deck.deck_type()}!")
        self.update_page_display()

        progress_thread = threading.Thread(target=self._progress_updater, daemon=True)
        progress_thread.start()

        try:
            print("Soundboard running. Press Ctrl+C to exit.")
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            self.running = False
            self.deck.reset()
            self.deck.close()
            pygame.mixer.quit()

    # --- INPUT HANDLING ---

    def key_change_callback(self, deck, key, state):
        if key == 12: # STOP
            if state:
                self.stop_held = True
                self.stop_action_taken = False
            else:
                self.stop_held = False
                if not self.stop_action_taken:
                    pygame.mixer.fadeout(1000)
            return

        if key == 10 and state:   # Prev Page
            if self.current_page > 0:
                self.current_page -= 1
                self.update_page_display()
                self._save_state() # Save state on page change

        elif key == 11 and state: # Next Page
            if self.current_page < len(self.pages) - 1:
                self.current_page += 1
                self.update_page_display()
                self._save_state() # Save state on page change

        elif key == 13: # Vol Down
            if state:
                self.vol_down_held = True
                self.do_volume_tick(-0.05)
                self.last_vol_tick = time.time() + 0.4
            else:
                self.vol_down_held = False
                self._save_state()

        elif key == 14: # Vol Up
            if state:
                self.vol_up_held = True
                self.do_volume_tick(0.05)
                self.last_vol_tick = time.time() + 0.4
            else:
                self.vol_up_held = False
                self._save_state()

        elif key < 10: # Sound Buttons
            if state:
                self.volume_action_taken = False
                track_path = self._get_track_path(key)
                if track_path:
                    self.held_sound_keys.add(key)
                    self.render_and_update_key(13)
                    self.render_and_update_key(14)
            else:
                if self.stop_held:
                    self.stop_specific_sound(key)
                    self.stop_action_taken = True
                elif not self.volume_action_taken:
                    self.play_sound(key)

                self.held_sound_keys.discard(key)
                self.render_and_update_key(13)
                self.render_and_update_key(14)

    def do_volume_tick(self, delta):
        if self.held_sound_keys:
            for key in self.held_sound_keys:
                track_path = self._get_track_path(key)
                if track_path:
                    current_vol = self.track_volumes.get(track_path, 1.0)
                    new_vol = max(0.0, min(1.0, current_vol + delta))
                    self.track_volumes[track_path] = new_vol
                    self.volume_action_taken = True

                    if track_path in self.sound_cache:
                        self.sound_cache[track_path].set_volume(new_vol)
        else:
            self.volume = max(0.0, min(1.0, self.volume + delta))
            for i in range(pygame.mixer.get_num_channels()):
                pygame.mixer.Channel(i).set_volume(self.volume)

        self.render_and_update_key(13)
        self.render_and_update_key(14)

    def _get_track_path(self, key_index):
        page_data = self.pages[self.current_page]
        buttons = page_data.get('buttons', {})
        if key_index in buttons:
            return buttons[key_index].get('track')
        return None

    def play_sound(self, key_index):
        track_path = self._get_track_path(key_index)
        if not track_path or not os.path.exists(track_path):
            print(f"Track not found: {track_path}")
            return

        if track_path not in self.sound_cache:
            sound = pygame.mixer.Sound(track_path)
            sound.set_volume(self.track_volumes.get(track_path, 1.0))
            self.sound_cache[track_path] = sound

        sound = self.sound_cache[track_path]
        track_id = (self.current_page, key_index)

        if track_id not in self.active_playback:
            self.active_playback[track_id] = []

        channel = pygame.mixer.find_channel()
        if channel:
            channel.set_volume(self.volume)
            channel.play(sound)

            self.active_playback[track_id].append({
                'channel': channel,
                'start_time': time.time(),
                'duration': sound.get_length()
            })
            self.render_and_update_key(12)

    def stop_specific_sound(self, key_index):
        track_id = (self.current_page, key_index)
        if track_id in self.active_playback:
            for instance in self.active_playback[track_id]:
                instance['channel'].fadeout(1000)

    # --- RENDERING & UI ---

    def update_page_display(self):
        for key in range(15):
            self.render_and_update_key(key)

    def render_and_update_key(self, key_index, progress=0.0):
        with self.render_lock:
            if key_index >= 10:
                image = self.generate_control_image(key_index)
            else:
                image = self.generate_sound_image(key_index, progress)

            if image:
                deck_image = PILHelper.to_native_format(self.deck, image)
                self.deck.set_key_image(key_index, deck_image)

    def generate_control_image(self, key_index):
        image = PILHelper.create_image(self.deck)
        draw = ImageDraw.Draw(image)

        label, color = ("", "black")

        is_track_mode = bool(self.held_sound_keys)
        display_vol = self.volume

        if is_track_mode:
            primary_key = list(self.held_sound_keys)[0]
            track_path = self._get_track_path(primary_key)
            if track_path:
                display_vol = self.track_volumes.get(track_path, 1.0)

        if key_index == 10:
            is_disabled = (self.current_page == 0)
            color = "#1a1a1a" if is_disabled else "#333333"
            if is_disabled:
                label = "<"
            else:
                target_idx = self.current_page - 1
                target_title = self.pages[target_idx].get('title', f'Pg {target_idx + 1}')
                label = f"<\n{target_title}"

        elif key_index == 11:
            is_disabled = (self.current_page == len(self.pages) - 1)
            color = "#1a1a1a" if is_disabled else "#333333"
            if is_disabled:
                label = ">"
            else:
                target_idx = self.current_page + 1
                target_title = self.pages[target_idx].get('title', f'Pg {target_idx + 1}')
                label = f">\n{target_title}"

        elif key_index == 12:
            color = "#880000"
            active_count = len(self.active_playback)
            label = f"STOP\n({active_count})" if active_count > 0 else "STOP"

        elif key_index == 13:
            color = "#004455" if is_track_mode else "#444400"
            prefix = "Trk -" if is_track_mode else "Vol -"
            label = f"{prefix}\n{int(display_vol * 100)}%"

        elif key_index == 14:
            color = "#004455" if is_track_mode else "#444400"
            label = "Trk +" if is_track_mode else "Vol +"

        draw.rectangle((0, 0, image.width, image.height), fill=color)

        if key_index == 14:
            bar_height = 8
            fill_width = int(image.width * display_vol)
            draw.rectangle(
                (0, image.height - bar_height, fill_width, image.height),
                fill="#00FF00"
            )

        text_bbox = draw.multiline_textbbox((0, 0), label, align="center")
        text_w, text_h = text_bbox[2] - text_bbox[0], text_bbox[3] - text_bbox[1]
        x, y = (image.width - text_w) / 2, (image.height - text_h) / 2

        draw.multiline_text((x, y), label, fill="white", align="center")

        return image

    def generate_sound_image(self, key_index, progress):
        image = PILHelper.create_image(self.deck).convert("RGBA")
        page_data = self.pages[self.current_page]
        buttons = page_data.get('buttons', {})

        if 'background' in page_data:
            image.paste(Image.new("RGBA", image.size, page_data['background']))
        elif 'image' in page_data:
            page_img = self._get_cached_image(page_data['image'], image.size)
            if page_img: image.paste(page_img)

        if key_index in buttons:
            btn_config = buttons[key_index]

            if 'color' in btn_config:
                image.paste(Image.new("RGBA", image.size, btn_config['color']))
            if 'image' in btn_config:
                btn_img = self._get_cached_image(btn_config['image'], image.size)
                if btn_img: image.alpha_composite(btn_img)

            if 'label' in btn_config:
                draw = ImageDraw.Draw(image)
                label = btn_config['label'].replace('\\n', '\n')

                text_bbox = draw.multiline_textbbox((0, 0), label, align="center")
                text_w, text_h = text_bbox[2] - text_bbox[0], text_bbox[3] - text_bbox[1]
                x, y = (image.width - text_w) / 2, (image.height - text_h) / 2

                draw.multiline_text((x+2, y+2), label, fill="black", align="center")
                draw.multiline_text((x, y), label, fill="white", align="center")

        if progress > 0:
            overlay = Image.new('RGBA', image.size, (0, 0, 0, 0))
            draw = ImageDraw.Draw(overlay)
            bar_width = int(image.width * progress)
            draw.rectangle([(0, 0), (bar_width, image.height)], fill=(0, 255, 0, 100))
            image = Image.alpha_composite(image, overlay)

        return image.convert("RGB")

    def _get_cached_image(self, path, size):
        cache_key = f"{path}_{size[0]}x{size[1]}"
        if cache_key not in self.image_cache:
            if os.path.exists(path):
                img = Image.open(path).convert("RGBA")
                img = img.resize(size, Image.Resampling.LANCZOS)
                self.image_cache[cache_key] = img
            else:
                return None
        return self.image_cache[cache_key]

    # --- ANIMATION LOOP ---

    def _progress_updater(self):
        while self.running:
            now = time.time()

            if (self.vol_down_held or self.vol_up_held) and now > self.last_vol_tick:
                delta = -0.05 if self.vol_down_held else 0.05
                self.do_volume_tick(delta)
                self.last_vol_tick = now + 0.1

            needs_stop_update = False
            for track_id, instances in list(self.active_playback.items()):
                page_idx, btn_idx = track_id
                active_instances = [data for data in instances if data['channel'].get_busy()]

                if not active_instances:
                    del self.active_playback[track_id]
                    needs_stop_update = True
                    if page_idx == self.current_page:
                        self.render_and_update_key(btn_idx, progress=0.0)
                else:
                    self.active_playback[track_id] = active_instances
                    if page_idx == self.current_page:
                        latest = active_instances[-1]
                        elapsed = time.time() - latest['start_time']
                        progress = min(1.0, elapsed / latest['duration'])
                        self.render_and_update_key(btn_idx, progress)

            if needs_stop_update:
                self.render_and_update_key(12)

            time.sleep(0.05)

if __name__ == "__main__":
    board = StreamDeckSoundBoard("config.yaml")
    board.start()




# End of File

import struct
import logging
import asyncio
import time
from datetime import datetime, timedelta
from typing import Optional, Callable, Dict, Any, List, Tuple
from dataclasses import dataclass
from enum import Enum

try:
    from bleak import BleakClient, BleakScanner
    from bleak.backends.characteristic import BleakGATTCharacteristic
except ImportError:
    raise ImportError("Please install bleak: pip install bleak")

try:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    from cryptography.hazmat.backends import default_backend
except ImportError:
    raise ImportError("Please install cryptography: pip install cryptography")

from constants import UUIDS, AUTH_STATES, ALERT_TYPES, MUSICSTATE, Weekdays


class AuthState(Enum):
    """Authentication states"""
    DISCONNECTED = "disconnected"
    CONNECTED = "connected"
    AUTHENTICATING = "authenticating"
    AUTHENTICATED = "authenticated"
    FAILED = "failed"


class AlertType(Enum):
    """Alert types for notifications"""
    CALL = 3
    MISSED_CALL = 4
    MESSAGE = 5
    MAIL = 1


class MusicState(Enum):
    """Music playback states"""
    PLAYING = 0
    PAUSED = 1


@dataclass
class BatteryInfo:
    """Battery information"""
    level: int
    status: str
    last_level: int = 0
    last_charge: Optional[datetime] = None
    last_off: Optional[datetime] = None


@dataclass
class StepsInfo:
    """Steps and activity information"""
    steps: int
    meters: int
    calories: int
    fat_burned: int


@dataclass
class DeviceInfo:
    """Device information"""
    firmware_version: str
    hardware_version: str
    serial_number: str


@dataclass
class HeartRateData:
    """Heart rate measurement data"""
    bpm: int
    timestamp: datetime


class MiBand4Exception(Exception):
    """Base exception for Mi Band 4 operations"""
    pass


class AuthenticationException(MiBand4Exception):
    """Authentication related exceptions"""
    pass


class ConnectionException(MiBand4Exception):
    """Connection related exceptions"""
    pass


class MiBand4:
    """Mi Band 4 connector with full functionality"""
    
    def __init__(self, mac_address: str, auth_key: Optional[str] = None, timeout: float = 10.0):
        self.mac_address = mac_address.upper()
        self.auth_key = bytes.fromhex(auth_key) if auth_key else None
        self.timeout = timeout
        
        # Connection state
        self.client: Optional[BleakClient] = None
        self.auth_state = AuthState.DISCONNECTED
        self.connected = False
        
        # Characteristics
        self._characteristics: Dict[str, BleakGATTCharacteristic] = {}
        
        # Authentication state tracking
        self._auth_event = None
        
        # Heart rate monitoring
        self.heart_rate_callback: Optional[Callable[[HeartRateData], None]] = None
        self._heart_rate_monitoring = False
        
        # Music control callbacks
        self._music_play_callback: Optional[Callable[[], None]] = None
        self._music_pause_callback: Optional[Callable[[], None]] = None
        self._music_forward_callback: Optional[Callable[[], None]] = None
        self._music_back_callback: Optional[Callable[[], None]] = None
        self._music_volume_up_callback: Optional[Callable[[], None]] = None
        self._music_volume_down_callback: Optional[Callable[[], None]] = None
        self._music_focus_in_callback: Optional[Callable[[], None]] = None
        self._music_focus_out_callback: Optional[Callable[[], None]] = None
        
        # Lost device callbacks
        self._lost_device_callback: Optional[Callable[[], None]] = None
        self._found_device_callback: Optional[Callable[[], None]] = None
        
        # Music state
        self.pp_state = MusicState.PAUSED
        self.artist: Optional[str] = None
        self.album: Optional[str] = None
        self.track: Optional[str] = None
        self.volume: Optional[int] = None
        self.position: Optional[int] = None
        self.duration: Optional[int] = None
        
        # Setup logging
        self.logger = logging.getLogger(__name__)
        
    async def connect(self) -> bool:
        """Connect to Mi Band 4"""
        try:
            print(f"Connecting to {self.mac_address}...")
            
            self.client = BleakClient(self.mac_address, timeout=self.timeout)
            await self.client.connect()
            
            if not self.client.is_connected:
                raise ConnectionException("Failed to connect to device")
                
            self.connected = True
            self.auth_state = AuthState.CONNECTED
            
            # Discover characteristics
            await self._discover_characteristics()
            
            # Setup notifications
            await self._setup_notifications()
            
            print("Connected successfully")
            return True
            
        except Exception as e:
            print(f"Connection failed: {e}")
            self.connected = False
            raise ConnectionException(f"Connection failed: {e}")
    
    async def disconnect(self):
        """Disconnect from Mi Band 4"""
        try:
            # Stop any ongoing monitoring
            if self._heart_rate_monitoring:
                await self.stop_heart_rate_realtime()
                
            if self.client and self.client.is_connected:
                await self.client.disconnect()
                
            self.connected = False
            self.auth_state = AuthState.DISCONNECTED
            self._characteristics.clear()
            print("Disconnected")
            
        except Exception as e:
            print(f"Disconnect error: {e}")
    
    async def authenticate(self) -> bool:
        """Authenticate with Mi Band 4 using auth key"""
        if not self.auth_key:
            print("No auth key provided, skipping authentication")
            self.auth_state = AuthState.AUTHENTICATED
            return True
            
        if not self.connected:
            raise ConnectionException("Device not connected")
        
        try:
            self.auth_state = AuthState.AUTHENTICATING
            print("Starting authentication...")
            
            # Create an event to wait for auth completion
            self._auth_event = asyncio.Event()
            
            # Request random number
            await self._request_random_number()
            
            # Wait for authentication to complete (with timeout)
            try:
                await asyncio.wait_for(self._auth_event.wait(), timeout=10.0)
            except asyncio.TimeoutError:
                raise AuthenticationException("Authentication timeout")
                
            if self.auth_state == AuthState.AUTHENTICATED:
                print("Authentication successful")
                return True
            else:
                raise AuthenticationException("Authentication failed")
                
        except Exception as e:
            self.auth_state = AuthState.FAILED
            print(f"Authentication failed: {e}")
            raise AuthenticationException(f"Authentication failed: {e}")
    
    async def get_device_info(self) -> DeviceInfo:
        """Get device information"""
        try:
            firmware = await self._read_characteristic(UUIDS.CHARACTERISTIC_REVISION)
            hardware = await self._read_characteristic(UUIDS.CHARACTERISTIC_HRDW_REVISION)  
            serial = await self._read_characteristic(UUIDS.CHARACTERISTIC_SERIAL)
            
            return DeviceInfo(
                firmware_version=firmware.decode('utf-8', errors='ignore'),
                hardware_version=hardware.decode('utf-8', errors='ignore'),
                serial_number=serial.decode('utf-8', errors='ignore')
            )
            
        except Exception as e:
            raise MiBand4Exception(f"Failed to get device info: {e}")
    
    async def get_battery_info(self) -> BatteryInfo:
        """Get battery information"""
        try:
            data = await self._read_characteristic(UUIDS.CHARACTERISTIC_BATTERY)
            
            if len(data) >= 20:
                level = data[1] if len(data) >= 2 else 0
                last_level = data[19] if len(data) >= 20 else 0
                status = "normal" if data[2] == 0x0 else "charging" if len(data) >= 3 else "unknown"
                
                # Parse timestamps
                last_charge = self._parse_date(data[11:18]) if len(data) >= 18 else None
                last_off = self._parse_date(data[3:10]) if len(data) >= 10 else None
                
                return BatteryInfo(
                    level=level,
                    status=status,
                    last_level=last_level,
                    last_charge=last_charge['date'] if last_charge else None,
                    last_off=last_off['date'] if last_off else None
                )
            else:
                level = data[1] if len(data) >= 2 else 0
                status = "normal" if data[2] == 0x0 else "charging" if len(data) >= 3 else "unknown"
                return BatteryInfo(level=level, status=status)
            
        except Exception as e:
            raise MiBand4Exception(f"Failed to get battery info: {e}")
    
    async def get_steps(self) -> StepsInfo:
        """Get step count and activity data"""
        if not self._is_authenticated():
            raise AuthenticationException("Authentication required for steps data")
            
        try:
            data = await self._read_characteristic(UUIDS.CHARACTERISTIC_STEPS)
            
            steps = struct.unpack('h', data[1:3])[0] if len(data) >= 3 else 0
            meters = struct.unpack('h', data[5:7])[0] if len(data) >= 7 else 0
            fat_burned = struct.unpack('h', data[2:4])[0] if len(data) >= 4 else 0
            calories = struct.unpack('b', data[9:10])[0] if len(data) >= 10 else 0
            
            return StepsInfo(
                steps=steps,
                meters=meters,
                calories=calories,
                fat_burned=fat_burned
            )
            
        except Exception as e:
            raise MiBand4Exception(f"Failed to get steps: {e}")
    
    async def get_heart_rate_one_time(self) -> int:
        """Get a single heart rate measurement"""
        if not self._is_authenticated():
            raise AuthenticationException("Authentication required for heart rate")
            
        try:
            print("Starting heart rate measurement (this may take 10-30 seconds)...")
            
            # Stop continuous monitoring
            await self._write_characteristic(UUIDS.CHARACTERISTIC_HEART_RATE_CONTROL, b'\x15\x01\x00')
            # Stop manual
            await self._write_characteristic(UUIDS.CHARACTERISTIC_HEART_RATE_CONTROL, b'\x15\x02\x00')
            
            # Enable heart rate notifications
            await self._enable_heart_rate_notifications()
            
            # Start manual measurement
            await self._write_characteristic(UUIDS.CHARACTERISTIC_HEART_RATE_CONTROL, b'\x15\x02\x01')
            
            # Wait for heart rate data (with timeout)
            start_time = time.time()
            while time.time() - start_time < 30:  # 30 second timeout
                await asyncio.sleep(0.5)
                # Check if we received heart rate data via notification
                if hasattr(self, '_last_heart_rate'):
                    rate = self._last_heart_rate
                    delattr(self, '_last_heart_rate')
                    print(f"Heart rate: {rate} BPM")
                    return rate
                    
            raise MiBand4Exception("Heart rate measurement timeout")
            
        except Exception as e:
            raise MiBand4Exception(f"Failed to get heart rate: {e}")
    
    async def start_heart_rate_realtime(self, callback: Callable[[HeartRateData], None]):
        """Start real-time heart rate monitoring"""
        if not self._is_authenticated():
            raise AuthenticationException("Authentication required for heart rate")
            
        try:
            self.heart_rate_callback = callback
            self._heart_rate_monitoring = True
            
            print("Starting real-time heart rate monitoring...")
            
            # Enable heart rate notifications
            await self._enable_heart_rate_notifications()
            
            # Stop any existing monitoring
            await self._write_characteristic(UUIDS.CHARACTERISTIC_HEART_RATE_CONTROL, b'\x15\x02\x00')
            await self._write_characteristic(UUIDS.CHARACTERISTIC_HEART_RATE_CONTROL, b'\x15\x01\x00')
            
            # Start continuous monitoring
            await self._write_characteristic(UUIDS.CHARACTERISTIC_HEART_RATE_CONTROL, b'\x15\x01\x01')
            
            print("Real-time heart rate monitoring started. Sending ping every 12 seconds...")
            
            # Send periodic ping to keep connection alive
            while self._heart_rate_monitoring:
                await asyncio.sleep(12)  # Ping every 12 seconds
                if self._heart_rate_monitoring:
                    await self._write_characteristic(UUIDS.CHARACTERISTIC_HEART_RATE_CONTROL, b'\x16')
                    
        except Exception as e:
            self._heart_rate_monitoring = False
            raise MiBand4Exception(f"Failed to start heart rate monitoring: {e}")
    
    async def stop_heart_rate_realtime(self):
        """Stop real-time heart rate monitoring"""
        try:
            self._heart_rate_monitoring = False
            self.heart_rate_callback = None
            
            # Stop heart rate monitoring
            await self._write_characteristic(UUIDS.CHARACTERISTIC_HEART_RATE_CONTROL, b'\x15\x01\x00')
            await self._write_characteristic(UUIDS.CHARACTERISTIC_HEART_RATE_CONTROL, b'\x15\x02\x00')
            
            print("Stopped heart rate monitoring")
            
        except Exception as e:
            print(f"Failed to stop heart rate monitoring: {e}")
    
    async def get_current_time(self) -> datetime:
        """Get current time from device"""
        try:
            data = await self._read_characteristic(UUIDS.CHARACTERISTIC_CURRENT_TIME)
            time_data = self._parse_date(data[:9])
            return time_data['date']
            
        except Exception as e:
            raise MiBand4Exception(f"Failed to get current time: {e}")
    
    async def set_current_time(self, date: datetime):
        """Set current time on device"""
        if not self._is_authenticated():
            raise AuthenticationException("Authentication required to set time")
            
        try:
            time_data = self._create_date_data(date)
            await self._write_characteristic(UUIDS.CHARACTERISTIC_CURRENT_TIME, time_data)
            print(f"Set time to {date}")
            
        except Exception as e:
            raise MiBand4Exception(f"Failed to set time: {e}")
    
    async def send_notification(self, alert_type: AlertType, title: str, message: str = ""):
        """Send notification to Mi Band 4"""
        try:
            # Construct notification data according to Mi Band 4 protocol
            if alert_type == AlertType.MESSAGE:
                base_value = b'\x05\x01'
            elif alert_type == AlertType.MISSED_CALL:
                base_value = b'\x04\x01'
            elif alert_type == AlertType.CALL:
                base_value = b'\x03\x01'
            elif alert_type == AlertType.MAIL:
                base_value = b'\x01\x01'
            else:
                raise ValueError(f"Unsupported alert type: {alert_type}")
                
            # Format message with proper spacing for Mi Band display
            full_text = f"{title}\x0a\x0a\x0a{message.replace('\\n', '\n')}"
            text_bytes = full_text.encode('utf-8')[:230]  # Limit length
            
            # Create notification packet
            data = base_value + text_bytes
            
            await self._write_characteristic(UUIDS.CHARACTERISTIC_CUSTOM_ALERT, data)
            print(f"Sent {alert_type.name} notification: {title}")
            
        except Exception as e:
            raise MiBand4Exception(f"Failed to send notification: {e}")
    
    async def set_music_info(self, state: MusicState, artist: str = None, album: str = None, 
                            track: str = None, volume: int = None, position: int = None, 
                            duration: int = None):
        """Set music track information"""
        try:
            self.pp_state = state
            self.artist = artist
            self.album = album
            self.track = track
            self.volume = volume
            self.position = position
            self.duration = duration
            
            await self._update_music_display()
            print(f"Updated music info: {track} by {artist}")
            
        except Exception as e:
            raise MiBand4Exception(f"Failed to set music info: {e}")
    
    def set_music_callbacks(self, play: Callable = None, pause: Callable = None,
                           forward: Callable = None, backward: Callable = None,
                           volume_up: Callable = None, volume_down: Callable = None,
                           focus_in: Callable = None, focus_out: Callable = None):
        """Set music control callbacks"""
        if play: self._music_play_callback = play
        if pause: self._music_pause_callback = pause
        if forward: self._music_forward_callback = forward
        if backward: self._music_back_callback = backward
        if volume_up: self._music_volume_up_callback = volume_up
        if volume_down: self._music_volume_down_callback = volume_down
        if focus_in: self._music_focus_in_callback = focus_in
        if focus_out: self._music_focus_out_callback = focus_out
    
    def set_lost_device_callbacks(self, lost: Callable = None, found: Callable = None):
        """Set lost device callbacks"""
        if lost: self._lost_device_callback = lost
        if found: self._found_device_callback = found
    
    async def set_alarm(self, hour: int, minute: int, days: Tuple[int, ...] = (), 
                       enabled: bool = True, snooze: bool = True, alarm_id: int = 0):
        """Set an alarm"""
        if not self._is_authenticated():
            raise AuthenticationException("Authentication required to set alarm")
            
        try:
            alarm_tag = alarm_id
            if enabled:
                alarm_tag |= 0x80
                if not snooze:
                    alarm_tag |= 0x40
            
            # Convert days to bitmask
            days_mask = 0
            for day in days:
                if 1 <= day <= 7:
                    days_mask |= (1 << (day - 1))
            
            # Create alarm data
            alarm_data = struct.pack('<BBBB', alarm_tag, hour, minute, days_mask)
            config_data = b'\x02' + alarm_data
            
            await self._write_characteristic(UUIDS.CHARACTERISTIC_CONFIGURATION, config_data)
            print(f"Set alarm {alarm_id}: {hour:02d}:{minute:02d}, enabled={enabled}")
            
        except Exception as e:
            raise MiBand4Exception(f"Failed to set alarm: {e}")
    
    # Private methods
    
    async def _discover_characteristics(self):
        """Discover and cache characteristics"""
        if not self.client:
            raise ConnectionException("Client not connected")
            
        try:
            # Get all services and characteristics
            for service in self.client.services:
                for char in service.characteristics:
                    self._characteristics[char.uuid.lower()] = char
                    
        except Exception as e:
            raise ConnectionException(f"Failed to discover characteristics: {e}")
    
    async def _setup_notifications(self):
        """Setup notification handlers"""
        try:
            # Enable auth notifications
            auth_char = self._get_characteristic(UUIDS.CHARACTERISTIC_AUTH)
            if auth_char:
                await self.client.start_notify(auth_char, self._auth_notification_handler)
            
            # Enable music notifications
            music_char = self._get_characteristic(UUIDS.CHARACTERISTIC_MUSIC_NOTIFICATION)
            if music_char:
                await self.client.start_notify(music_char, self._music_notification_handler)
                
        except Exception as e:
            raise ConnectionException(f"Failed to setup notifications: {e}")
    
    def _get_characteristic(self, uuid: str) -> Optional[BleakGATTCharacteristic]:
        """Get characteristic by UUID"""
        # Handle both string UUIDs and integer UUIDs
        if isinstance(uuid, int):
            uuid = f"0000{uuid:04x}-0000-1000-8000-00805f9b34fb"
            
        return self._characteristics.get(uuid.lower())
    
    async def _read_characteristic(self, uuid: str) -> bytes:
        """Read characteristic value"""
        char = self._get_characteristic(uuid)
        if not char:
            raise MiBand4Exception(f"Characteristic not found: {uuid}")
            
        if not self.client:
            raise ConnectionException("Client not connected")
            
        return await self.client.read_gatt_char(char)
    
    async def _write_characteristic(self, uuid: str, data: bytes):
        """Write characteristic value"""
        char = self._get_characteristic(uuid)
        if not char:
            raise MiBand4Exception(f"Characteristic not found: {uuid}")
            
        if not self.client:
            raise ConnectionException("Client not connected")
            
        await self.client.write_gatt_char(char, data)
    
    async def _request_random_number(self):
        """Request random number for authentication"""
        print("Requesting random number...")
        await self._write_characteristic(
            UUIDS.CHARACTERISTIC_AUTH,
            struct.pack('<2s', b'\x02\x00')
        )
    
    async def _send_encrypted_random_number(self, random_data: bytes):
        """Send encrypted random number"""
        if not self.auth_key:
            raise AuthenticationException("No auth key available")
            
        print("Sending encrypted random number...")
        encrypted = self._encrypt(random_data)
        cmd = struct.pack('<2s', b'\x03\x00') + encrypted
        
        await self._write_characteristic(
            UUIDS.CHARACTERISTIC_AUTH,
            struct.pack('<18s', cmd)
        )
    
    async def _send_auth_key(self):
        """Send authentication key to device"""
        if not self.auth_key:
            raise AuthenticationException("No auth key available")
            
        print("Sending auth key...")
        # Format: \x01\x00 + 16-byte auth key
        auth_data = struct.pack('<18s', b'\x01\x00' + self.auth_key)
        
        await self._write_characteristic(
            UUIDS.CHARACTERISTIC_AUTH,
            auth_data
        )
    
    def _encrypt(self, data: bytes) -> bytes:
        """Encrypt data using AES ECB"""
        if not self.auth_key:
            raise AuthenticationException("No auth key available")
            
        cipher = Cipher(
            algorithms.AES(self.auth_key),
            modes.ECB(),
            backend=default_backend()
        )
        encryptor = cipher.encryptor()
        return encryptor.update(data) + encryptor.finalize()
    
    def _is_authenticated(self) -> bool:
        """Check if device is authenticated"""
        return self.auth_state == AuthState.AUTHENTICATED or self.auth_key is None
    
    def _parse_date(self, data: bytes) -> Dict[str, Any]:
        """Parse date from device data"""
        try:
            year = struct.unpack('h', data[0:2])[0] if len(data) >= 2 else 1970
            month = struct.unpack('b', data[2:3])[0] if len(data) >= 3 else 1
            day = struct.unpack('b', data[3:4])[0] if len(data) >= 4 else 1
            hours = struct.unpack('b', data[4:5])[0] if len(data) >= 5 else 0
            minutes = struct.unpack('b', data[5:6])[0] if len(data) >= 6 else 0
            seconds = struct.unpack('b', data[6:7])[0] if len(data) >= 7 else 0
            day_of_week = struct.unpack('b', data[7:8])[0] if len(data) >= 8 else 0
            fractions256 = struct.unpack('b', data[8:9])[0] if len(data) >= 9 else 0
            
            return {
                "date": datetime(year, month, day, hours, minutes, seconds),
                "day_of_week": day_of_week,
                "fractions256": fractions256
            }
        except Exception:
            return {"date": datetime.now(), "day_of_week": 0, "fractions256": 0}
    
    def _create_date_data(self, date: datetime) -> bytes:
        """Create date data for device"""
        return struct.pack('hbbbbbbbxx', date.year, date.month, date.day,
                          date.hour, date.minute, date.second, date.isoweekday(), 0)
    
    async def _enable_heart_rate_notifications(self):
        """Enable heart rate notifications"""
        try:
            hr_char = self._get_characteristic(UUIDS.CHARACTERISTIC_HEART_RATE_MEASURE)
            if hr_char:
                await self.client.start_notify(hr_char, self._heart_rate_notification_handler)
        except Exception as e:
            print(f"Failed to enable heart rate notifications: {e}")
    
    async def _update_music_display(self):
        """Update music display on device"""
        try:
            # Create music data packet
            state_byte = b'\x00' if self.pp_state == MusicState.PLAYING else b'\x01'
            
            # Prepare text fields (truncate to reasonable lengths)
            artist_bytes = (self.artist or "").encode('utf-8')[:20]
            album_bytes = (self.album or "").encode('utf-8')[:20]
            track_bytes = (self.track or "").encode('utf-8')[:30]
            
            # Create the music packet (simplified version)
            music_data = state_byte + artist_bytes + b'\x00' + album_bytes + b'\x00' + track_bytes
            
            # Send via chunked transfer
            await self._write_chunked_data(0x03, music_data)
            
        except Exception as e:
            print(f"Failed to update music display: {e}")
    
    async def _write_chunked_data(self, data_type: int, data: bytes):
        """Write data using chunked transfer"""
        try:
            # Chunked transfer protocol (simplified)
            chunk_size = 16
            total_chunks = (len(data) + chunk_size - 1) // chunk_size
            
            for i in range(total_chunks):
                start_idx = i * chunk_size
                end_idx = min(start_idx + chunk_size, len(data))
                chunk = data[start_idx:end_idx]
                
                # Add chunk header
                chunk_header = struct.pack('<BBB', data_type, i, total_chunks)
                chunk_data = chunk_header + chunk
                
                await self._write_characteristic(UUIDS.CHARACTERISTIC_CHUNKED_TRANSFER, chunk_data)
                await asyncio.sleep(0.1)  # Small delay between chunks
                
        except Exception as e:
            print(f"Failed to write chunked data: {e}")
    
    # Notification handlers
    
    def _auth_notification_handler(self, sender, data: bytearray):
        """Handle authentication notifications"""
        try:
            if len(data) < 3:
                return
                
            # Check authentication response codes based on original implementation
            if data[:3] == b'\x10\x01\x01':
                print("Received auth init, requesting random number")
                asyncio.create_task(self._request_random_number())
            elif data[:3] == b'\x10\x01\x04':
                print("Key sending failed")
                self.auth_state = AuthState.FAILED
                if self._auth_event:
                    self._auth_event.set()
            elif data[:3] == b'\x10\x02\x01':
                if len(data) >= 19:  # 3 bytes header + 16 bytes random
                    random_data = data[3:19]
                    print("Received random number, sending encrypted response")
                    asyncio.create_task(self._send_encrypted_random_number(random_data))
                else:
                    print("Invalid random number response")
            elif data[:3] == b'\x10\x02\x04':
                print("Random number request failed")
                self.auth_state = AuthState.FAILED
                if self._auth_event:
                    self._auth_event.set()
            elif data[:3] == b'\x10\x03\x01':
                print("Authentication successful")
                self.auth_state = AuthState.AUTHENTICATED
                if self._auth_event:
                    self._auth_event.set()
            elif data[:3] == b'\x10\x03\x04':
                print("Encryption key failed, sending auth key")
                asyncio.create_task(self._send_auth_key())
            else:
                print(f"Unknown auth response: {data[:3].hex()}")
                self.auth_state = AuthState.FAILED
                if self._auth_event:
                    self._auth_event.set()
                    
        except Exception as e:
            print(f"Auth notification error: {e}")
            self.auth_state = AuthState.FAILED
            if self._auth_event:
                self._auth_event.set()
    
    def _heart_rate_notification_handler(self, sender, data: bytearray):
        """Handle heart rate notifications"""
        try:
            if len(data) >= 2:
                heart_rate = data[1]
                if heart_rate > 0:
                    hr_data = HeartRateData(bpm=heart_rate, timestamp=datetime.now())
                    
                    # For one-time measurements
                    self._last_heart_rate = heart_rate
                    
                    # For real-time monitoring
                    if self.heart_rate_callback:
                        self.heart_rate_callback(hr_data)
                
        except Exception as e:
            print(f"Heart rate notification error: {e}")
    
    def _music_notification_handler(self, sender, data: bytearray):
        """Handle music control notifications"""
        try:
            if len(data) >= 1:
                cmd = data[0]
                
                if cmd == 0x01 and self._music_play_callback:
                    self._music_play_callback()
                elif cmd == 0x02 and self._music_pause_callback:
                    self._music_pause_callback()
                elif cmd == 0x03 and self._music_forward_callback:
                    self._music_forward_callback()
                elif cmd == 0x04 and self._music_back_callback:
                    self._music_back_callback()
                elif cmd == 0x05 and self._music_volume_up_callback:
                    self._music_volume_up_callback()
                elif cmd == 0x06 and self._music_volume_down_callback:
                    self._music_volume_down_callback()
                    
        except Exception as e:
            print(f"Music notification error: {e}")


# Convenience functions
async def find_miband_devices() -> List[str]:
    """Find nearby Mi Band devices"""
    devices = []
    try:
        scanner = BleakScanner()
        found_devices = await scanner.discover()
        
        for device in found_devices:
            if device.name and "mi band" in device.name.lower():
                devices.append(device.address)
                
    except Exception as e:
        print(f"Device discovery failed: {e}")
        
    return devices
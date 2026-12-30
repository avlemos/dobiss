"""
Helper module for communicating with a Dobiss home automation system.
"""

import logging
import asyncio
from enum import IntEnum

RECV_SIZE = 1024
MAX_NUM_RETRIES = 10
TIMEOUT = 1  # We can use a short timeout on the LAN
CONNECT_TIMEOUT = 5  # Bound the TCP connect attempt; a dropped SYN would otherwise hang for minutes
RETRY_DELAY = 1  # Set the delay between retries in seconds

_LOGGER = logging.getLogger(__name__)


class DobissSystem:

    def __init__(self, host, port):

        self._host = host
        self._port = port
        self._connected = False

        self._reader = None
        self._writer = None
        self.recvBuffer = bytearray()

        # Serializes access to the single TCP connection: the protocol is a
        # strict request/response exchange, so concurrent callers (e.g. a
        # status poll racing a light toggle) must not interleave their
        # sendData/receiveResponse pairs.
        self._lock = asyncio.Lock()

        self.availableModules = []
        self.modules = {}
        self.outputs = []
        self.values = {}

    @property
    def host(self):
        """Return the host of this system."""
        return self._host

    @property
    def port(self):
        """Return the port of this system."""
        return self._port

    @property
    def connected(self):
        """True if the socket is connected"""
        return self._connected

    @property
    def lights(self):
        result = []
        for output in self.outputs:
            if output['type'] == DobissSystem.OutputType.Light:
                result.append(output)

        return result

    @property
    def fans(self):
        result = []
        for output in self.outputs:
            if output['type'] == DobissSystem.OutputType.Fan:
                result.append(output)

        return result

    @property
    def plugs(self):
        result = []
        for output in self.outputs:
            if output['type'] == DobissSystem.OutputType.Plug:
                result.append(output)

        return result

    async def connect(self):
        """Connect to a Dobiss system.
           Keeps trying to connect until it is successfully connected.
        """
        retry_delay = 1  # Initial delay in seconds
        retries = 0
        while not self._connected and retries < MAX_NUM_RETRIES:
            try:
                _LOGGER.info("connect through connect_logic")
                await self.connect_logic()
            except OSError as e:
                _LOGGER.error(f"Dobiss socket error while trying to connect: {str(e)}")
                self._connected = False
                retries += 1
                if retries < MAX_NUM_RETRIES:
                    _LOGGER.debug(f"Retrying in {retry_delay} seconds...")
                    await asyncio.sleep(retry_delay)
                    retry_delay *= 2  # Exponential backoff
                else:
                    _LOGGER.error("Maximum retry attempts reached. Connection failed.")
                    break

    async def connect_logic(self):
        _LOGGER.info(f"Connecting to Dobiss system at IP {self.host} and port {self.port}")
        # Bound the connect attempt: a firewalled host that drops SYN packets
        # would otherwise hang until the OS TCP timeout (minutes). TimeoutError
        # is an OSError subclass, so connect()'s retry loop handles it.
        self._reader, self._writer = await asyncio.wait_for(
            asyncio.open_connection(self.host, self.port), CONNECT_TIMEOUT
        )
        self._connected = True
        _LOGGER.info("Connected to Dobiss system.")

    def disconnect(self):
        """Disconnect from the connected Dobiss system."""
        _LOGGER.info("Disconnecting from Dobiss system")
        try:
            if self._writer is not None:
                self._writer.close()
        except OSError as e:
            _LOGGER.error(f"Dobiss socket error {str(e)}")
        finally:
            self._reader = None
            self._writer = None
            self._connected = False
            # Bytes left over from a previous connection would misalign every
            # following response, so never carry them over.
            self.recvBuffer = bytearray()

    async def sendData(self, data):
        """Send data to a Dobiss system.
           Reconnects and retries once if sending fails.
        """
        _LOGGER.debug(f"sendData {str(data)}")

        if self._writer is None:
            _LOGGER.debug("We are not ready yet to sendData")
            return False

        try:
            self._writer.write(data)
            await self._writer.drain()
            return True
        except OSError as e:
            _LOGGER.error(f"Dobiss socket error on sending data {str(e)}")
            await self.reconnect(data)

    async def reconnect(self, data):
        _LOGGER.info("Dobiss for the reconnect")
        self.disconnect()
        await self.connect()
        if data:
            await self.sendData(data)

    async def receiveResponse(self, sentDataSize, responseSize):
        """Receive response"""

        # Receive until we have enough data
        # The data consists of the sent data (padded to 32 bytes) and then the response data (padded to 32 bytes)
        sentDataPaddingSize = (32 - (sentDataSize % 32)) % 32
        responsePaddingSize = (32 - (responseSize % 32)) % 32
        totalSize = sentDataSize + sentDataPaddingSize + responseSize + responsePaddingSize

        numRetries = 0

        while (len(self.recvBuffer) < totalSize) and (numRetries < MAX_NUM_RETRIES) and self._reader is not None:
            try:
                # Bound each read so a silent controller cannot hang the caller
                # forever (e.g. a light toggle, which has no coordinator timeout).
                received_data = await asyncio.wait_for(self._reader.read(RECV_SIZE), TIMEOUT)

                if received_data:
                    self.recvBuffer += received_data
                else:
                    # Peer closed the connection: no more data will arrive.
                    _LOGGER.error("Dobiss closed the connection while receiving data")
                    self.disconnect()
                    return bytearray()

            except TimeoutError:
                # No data within TIMEOUT: count the attempt and retry; the
                # incomplete response is dropped once MAX_NUM_RETRIES is hit.
                numRetries += 1
                _LOGGER.debug(
                    f"Timeout waiting for response data (attempt {numRetries}/{MAX_NUM_RETRIES})"
                )

            except OSError as e:
                _LOGGER.error(f"Dobiss socket error while receiving data: {str(e)}")
                self.disconnect()
                return bytearray()

        if len(self.recvBuffer) < totalSize:
            # Incomplete response: drop it rather than letting it shift the
            # next response.
            self.recvBuffer = bytearray()
            return bytearray()

        # We first receive the original packet back
        # TODO Actually check the content
        # original = self.recvBuffer[:sentDataSize]

        # The actual response data
        responseData = bytearray()
        if responseSize > 0:
            start = sentDataSize + sentDataPaddingSize
            end = start + responseSize
            responseData = self.recvBuffer[start:end]

        # Remove the response from the buffer        
        self.recvBuffer = self.recvBuffer[totalSize:]

        return responseData

    async def importFullInstallation(self):
        """Import the installation, all modules, their outputs and their status."""

        # Import the installation list first; if the controller doesn't answer,
        # keep the last known configuration instead of wiping it.
        if not await self.importInstallation():
            return

        # Start from a clean slate so a re-import (e.g. via the importInstallation
        # service) replaces the previous configuration instead of appending to
        # it. Rebind instead of mutating: coordinator.data may still reference
        # the previous values dict until the next refresh.
        self.modules = {}
        self.outputs = []
        self.values = {}

        # Import modules
        for moduleAddr in self.availableModules:
            await self.importModule(moduleAddr)

        # Outputs and their current value
        for moduleAddr, module in self.modules.items():
            await self.importOutputs(module['address'], module['type'], module['outputCount'])
            await self.requestStatus(module['address'], module['type'], module['outputCount'])

    async def importInstallation(self):
        """Import the installation. Returns True if the controller answered correctly."""
        data = bytearray.fromhex("AF 0B 00 00 30 00 10 01 10 FF FF FF FF FF FF AF")

        async with self._lock:
            await self.sendData(data)
            installationData = await self.receiveResponse(len(data), 16)

        if len(installationData) != 16:
            _LOGGER.error(
                f"Invalid data received trying to import installation: received {len(installationData)} bytes instead of 16")
            return False

        # Parse the installation
        self.availableModules = []

        # First 11 bytes (bits 0-81) contain whether or not there is a module with the specific address (1-82)
        for i in range(0, 82):
            byteNum = int(i / 8)
            bitNum = int(i % 8)
            hasModule = (installationData[byteNum] >> bitNum) & 1
            if hasModule:
                channelAddr = i + 1
                self.availableModules.append(channelAddr)

        _LOGGER.debug("Available modules: " + str(self.availableModules))
        return True

    class ModuleType(IntEnum):
        """The type of module."""
        Relais = 0x08
        Dimmer = 0x10
        V0_10 = 0x18

    async def importModule(self, moduleAddr):
        """Import a module."""

        # Import the module
        # data = bytearray.fromhex("AF 10 FF " + chr(moduleAddr).encode('hex') + " 00 00 10 01 10 FF FF FF FF FF FF AF")
        data = bytearray.fromhex("AF 10 FF " + f"{moduleAddr:02x}" + " 00 00 10 01 10 FF FF FF FF FF FF AF")

        async with self._lock:
            await self.sendData(data)
            moduleData = await self.receiveResponse(len(data), 16)

        if len(moduleData) != 16:
            _LOGGER.error(f"Invalid data received trying to import module: received {len(moduleData)} bytes instead of 16")
            return

        # moduleAddr = ord(moduleData[0])
        # moduleType = ord(moduleData[14])
        # master = ord(moduleData[2])
        moduleAddr = moduleData[0]
        moduleType = DobissSystem.ModuleType(moduleData[14])
        master = moduleData[2]
        masterLSB = master & 1
        isMaster = (masterLSB == 1)

        # 12 outputs for relais, 4 for dimmers
        if moduleType == DobissSystem.ModuleType.Relais:
            outputCount = 12
        else:
            outputCount = 4

        # Cache the module
        self.modules[moduleAddr] = {
            'address': moduleAddr,
            'type': moduleType,
            'isMaster': isMaster,
            'outputCount': outputCount
        }

        _LOGGER.debug(f"Module {moduleAddr} imported: " + str(self.modules[moduleAddr]))

    class OutputType(IntEnum):
        """The type of output."""
        Light = 0x00
        Plug = 0x01
        Fan = 0x02
        Up = 0x03
        Down = 0x04

    async def importOutputs(self, moduleAddr, moduleType, outputCount):
        """Import the outputs of a module."""

        # Import the module
        # data = bytearray.fromhex("AF 10 " + chr(moduleType).encode('hex') +  + chr(moduleAddr).encode('hex') + " 01 00 20 " + chr(outputCount).encode('hex') + " 20 FF FF FF FF FF FF AF")
        data = bytearray.fromhex(
            "AF 10 " + f"{moduleType.value:02x}" + f"{moduleAddr:02x}" + " 01 00 20 " + f"{outputCount:02x}" + " 20 FF FF FF FF FF FF AF")

        # <module.outputCount> lines of 32 bytes
        # Output names of 30 characters; convert byte array to string;
        # data[30] = icon type (0=light, 1=plug, 2=fan, 3=up, 4=down); data[31] = group index
        async with self._lock:
            await self.sendData(data)
            outputsData = await self.receiveResponse(len(data), 32 * outputCount)

        if len(outputsData) != 32 * outputCount:
            _LOGGER.error(
                f"Invalid data received trying to import module: received {len(outputsData)} bytes instead of {32 * outputCount}")
            return

        for outputIndex in range(0, outputCount):
            line = outputsData[outputIndex * 32: (outputIndex + 1) * 32]
            outputName = line[0:30].strip().decode()
            outputType = DobissSystem.OutputType(line[30])
            groupIndex = line[31]

            # Cache the output
            self.outputs.append({
                'moduleAddress': moduleAddr,
                'index': outputIndex,
                'name': outputName,
                'type': outputType,
                'groupIndex': groupIndex
            })

            _LOGGER.debug(f"Output imported: " + str(self.outputs[len(self.outputs) - 1]))

    async def requestStatus(self, moduleAddr, moduleType, outputCount):
        """Request the status of all outputs of a module."""
        async with self._lock:
            await self._requestStatusUnlocked(moduleAddr, moduleType, outputCount)

    async def _requestStatusUnlocked(self, moduleAddr, moduleType, outputCount):
        """Request the status of all outputs of a module. Caller must hold self._lock."""

        # Request the status
        data = bytearray.fromhex(
            "AF 01 " + f"{moduleType.value:02x}" + f"{moduleAddr:02x}" + " 00 00 00 01 00 FF FF FF FF FF FF AF")

        await self.sendData(data)
        statusData = await self.receiveResponse(len(data), 16)

        if len(statusData) != 16:
            _LOGGER.error(f"Invalid data received trying to import module: received {len(statusData)} bytes instead of 16")
            return

        if not moduleAddr in self.values:
            self.values[moduleAddr] = []

        for outputIndex in range(0, outputCount):
            value = statusData[outputIndex]

            # Cache the value
            if len(self.values[moduleAddr]) <= outputIndex:
                self.values[moduleAddr].append(value)
            else:
                self.values[moduleAddr][outputIndex] = value

    async def requestAllStatus(self):
        """Request the status of all outputs of all modules."""

        for moduleAddr, module in self.modules.items():
            await self.requestStatus(module['address'], module['type'], module['outputCount'])

    async def pollAllStatus(self):
        """Connect, request the status of all outputs, and disconnect again.

        The whole cycle holds the lock, so an action can never use the
        connection while the poll is opening or closing it.
        """
        async with self._lock:
            await self.connect()
            try:
                for moduleAddr, module in self.modules.items():
                    await self._requestStatusUnlocked(module['address'], module['type'], module['outputCount'])
            finally:
                # Release the connection so other clients (e.g. the Dobiss Pro app) can use the controller
                self.disconnect()

    class Action(IntEnum):
        """The type of action."""
        TurnOff = 0x00
        TurnOn = 0x01
        Toggle = 0x02

    async def setOn(self, moduleAddr, outputIndex, brightness=100):
        """Switch an output on."""
        _LOGGER.debug("setOn")
        action = DobissSystem.Action.TurnOn
        await self.sendAction(moduleAddr, outputIndex, action, brightness)

    async def setOff(self, moduleAddr, outputIndex):
        """Switch an output off."""
        _LOGGER.debug("setOff")
        action = DobissSystem.Action.TurnOff
        await self.sendAction(moduleAddr, outputIndex, action)

    async def toggle(self, moduleAddr, outputIndex):
        """Toggle an output."""
        _LOGGER.debug("toggle")
        action = DobissSystem.Action.Toggle
        await self.sendAction(moduleAddr, outputIndex, action)

    async def sendAction(self, moduleAddr, outputIndex, action, value=100, delayOn=0xFF, delayOff=0xFF, softDim=0xFF,
                   red=0xFF):
        """Generic method to send an action to an output.
        Ensures connection is available for the duration of the command and
        releases it afterwards if we established it here.
        """
        _LOGGER.debug("sendAction")
        async with self._lock:
            established_here = False
            if not self.connected:
                await self.connect()
                established_here = True
            try:
                # Send the request header
                headerData = bytearray.fromhex("AF 02 FF " + f"{moduleAddr:02x}" + " 00 00 08 01 08 FF FF FF FF FF FF AF")
                await self.sendData(headerData)

                # Note: no additional data is sent back, but the echo must be consumed
                await self.receiveResponse(len(headerData), 0)

                # Send the request data
                requestData = bytes((moduleAddr, outputIndex, action.value, delayOn, delayOff, int(value), softDim, red))
                await self.sendData(requestData)

                # Note: no additional data is sent back, but the echo must be consumed
                await self.receiveResponse(len(requestData), 0)
            finally:
                if established_here:
                    self.disconnect()


async def async_can_connect(host: str, port: int, attempts: int = 2) -> bool:
    """Return True if host:port accepts a connection and answers a Dobiss query.

    Used by the config and options flows to validate input before saving.
    Retries once to ride out a collision with an ongoing poll — the controller
    serves one connection at a time.
    """
    for attempt in range(attempts):
        system = DobissSystem(host, port)
        try:
            # Single connect attempt, bounded by CONNECT_TIMEOUT (no retry loop).
            await system.connect_logic()
            # Bound the query so a non-Dobiss host that accepts TCP but never
            # answers can't stall the flow for the full receive-retry cycle.
            # A real controller answers in milliseconds.
            if await asyncio.wait_for(system.importInstallation(), 3):
                return True
        except OSError:
            # Includes TimeoutError: unreachable host, refused connection, or a
            # firewalled host that drops the SYN.
            pass
        finally:
            system.disconnect()
        if attempt < attempts - 1:
            await asyncio.sleep(1)
    return False

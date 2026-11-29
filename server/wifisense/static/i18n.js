"use strict";

const I18n = (() => {
  const messages = {
    "brand": { en: "WiFi Sensing", nl: "WiFi Sensing" },
    "language": { en: "Language", nl: "Taal" },
    "language.en": { en: "English", nl: "English" },
    "language.nl": { en: "Nederlands", nl: "Nederlands" },
    "posture.walking": { en: "walking", nl: "lopend" },
    "posture.standing": { en: "standing", nl: "staand" },
    "posture.sitting": { en: "sitting", nl: "zittend" },
    "posture.lying": { en: "lying", nl: "liggend" },
    "posture.unknown": { en: "Unknown posture", nl: "Onbekende houding" },
    "installFirmware": { en: "Install ESP32 firmware", nl: "ESP32-firmware installeren" },
    "flash.otaUrl": { en: "OTA server origin (optional)", nl: "OTA-serveradres (optioneel)" },
    "flash.otaToken": { en: "OTA node token (optional)", nl: "OTA-nodetoken (optioneel)" },
    "flash.otaHint": { en: "Fill in both OTA fields only if network updates are enabled on your server.", nl: "Vul beide OTA-velden alleen in als netwerkupdates op je server zijn ingeschakeld." },
    "flash.invalidOta": { en: "Use the server's HTTP(S) origin and a 32–64 character URL-safe node token.", nl: "Voer het HTTP(S)-adres van de server en een URL-veilig nodetoken van 32–64 tekens in." },
    "flash.noOtaBundle": { en: "This firmware bundle predates network updates. Choose a newer bundle or clear the OTA fields.", nl: "Dit firmwarepakket ondersteunt nog geen netwerkupdates. Kies een nieuwer pakket of wis de OTA-velden." },
    "flash.unknownSize": { en: "Could not detect the size of the board's flash memory.", nl: "De grootte van het flashgeheugen kon niet worden bepaald." },
    "flash.smallFlash": { en: "This bundle needs at least {size} MB of flash memory.", nl: "Dit pakket vereist minimaal {size} MB flashgeheugen." },
    "ota.title": { en: "Network firmware updates", nl: "Firmware-updates via het netwerk" },
    "auth.logout": { en: "Sign out", nl: "Afmelden" },
    "auth.admin": { en: "Admin", nl: "Beheerder" },
    "auth.viewer": { en: "Viewer", nl: "Kijker" },
    "ota.token": { en: "OTA administrator token", nl: "OTA-beheerderstoken" },
    "ota.connect": { en: "Load nodes", nl: "Nodes laden" },
    "ota.chip": { en: "Chip", nl: "Chip" },
    "ota.file": { en: "WiFi Sensing application image (.bin)", nl: "WiFi Sensing-applicatiebestand (.bin)" },
    "ota.upload": { en: "Upload firmware", nl: "Firmware uploaden" },
    "ota.update": { en: "Update", nl: "Bijwerken" },
    "ota.updateAll": { en: "Update all eligible nodes", nl: "Alle geschikte nodes bijwerken" },
    "ota.queuedCount": { en: "Queued {count} node update(s).", nl: "Update voor {count} node(s) in de wachtrij gezet." },
    "ota.uploaded": { en: "Firmware {version} uploaded.", nl: "Firmware {version} geüpload." },
    "ota.disabled": { en: "OTA is disabled in the server configuration.", nl: "OTA staat uit in de serverconfiguratie." },
    "ota.unauthorized": { en: "The administrator token is incorrect.", nl: "Het beheerderstoken is onjuist." },
    "ota.invalid": { en: "Use the WiFi Sensing application image for the selected chip.", nl: "Gebruik het WiFi Sensing-applicatiebestand voor de gekozen chip." },
    "ota.unavailable": { en: "No eligible online nodes have matching firmware.", nl: "Er zijn geen geschikte online nodes met passende firmware." },
    "ota.error": { en: "Could not contact the OTA server. Try again.", nl: "Kan de OTA-server niet bereiken. Probeer opnieuw." },
    "ota.firmware": { en: "Firmware", nl: "Firmware" },
    "ota.waiting": { en: "Waiting for node", nl: "Wachten op node" },
    "ota.ready": { en: "Online", nl: "Online" },
    "ota.queued": { en: "Queued", nl: "In wachtrij" },
    "ota.offered": { en: "Waiting for download", nl: "Wachten op download" },
    "ota.downloading": { en: "Downloading {progress}%", nl: "Downloaden {progress}%" },
    "ota.rebooting": { en: "Restarting", nl: "Opnieuw opstarten" },
    "ota.complete": { en: "Update complete", nl: "Update voltooid" },
    "ota.rolled_back": { en: "Previous firmware restored", nl: "Vorige firmware hersteld" },
    "ota.failed": { en: "Update failed", nl: "Update mislukt" },
    "ota.timeout": { en: "Update timed out", nl: "Update duurde te lang" },
    "save": { en: "Save", nl: "Opslaan" },
    "cancel": { en: "Cancel", nl: "Annuleren" },
    "name": { en: "Name", nl: "Naam" },
    "floor": { en: "Floor", nl: "Verdieping" },
    "layout": { en: "Layout", nl: "Indeling" },
    "links": { en: "Links", nl: "Links" },
    "width": { en: "Width", nl: "Breedte" },
    "depth": { en: "Depth", nl: "Diepte" },
    "zone": { en: "Zone", nl: "Zone" },
    "privateZone": { en: "Private zone", nl: "Privézone" },
    "connecting": { en: "Connecting…", nl: "Verbinden…" },
    "heatmap": { en: "Heatmap", nl: "Warmtekaart" },
    "activity": { en: "Activity", nl: "Activiteit" },
    "activityPosture": { en: "Posture on the activity map", nl: "Houding op de activiteitskaart" },
    "allPostures": { en: "All", nl: "Alles" },
    "simulationTruth": { en: "Simulation ground truth", nl: "Simulatiewaarheid" },
    "addRoom": { en: "+ Room", nl: "+ Ruimte" },
    "addZone": { en: "+ Zone", nl: "+ Zone" },
    "widthMeters": { en: "Width (m)", nl: "Breedte (m)" },
    "depthMeters": { en: "Depth (m)", nl: "Diepte (m)" },
    "createRoom": { en: "Create room", nl: "Ruimte maken" },
    "drawHint": { en: "Draw the room layout yourself. The activity map shows where people walk, stand, sit or lie down and marks areas you can save as zones.", nl: "Teken zelf de indeling van de ruimtes. De activiteitskaart laat zien waar mensen lopen, staan, zitten of liggen en markeert plekken die je als zone kunt opslaan." },
    "excludedLink": { en: "Excluded because it crosses a private area", nl: "Uitgesloten omdat de link door privégebied loopt" },
    "lowNode": { en: "Low node", nl: "Node laag" },
    "highNode": { en: "High node", nl: "Node hoog" },
    "skeletonHint": { en: "The skeleton illustrates the estimated posture. Joint positions are simulated.", nl: "Het skelet toont de geschatte houding. De gewrichtsposities zijn gesimuleerd." },
    "privacy": { en: "Privacy", nl: "Privacy" },
    "privacyHint": { en: "A strip along walls you share with neighbours is excluded. Keep nodes off shared walls.", nl: "Langs muren die je deelt met de buren wordt een strook uitgesloten. Zet geen nodes op een gedeelde muur." },
    "activityZones": { en: "Zones from activity", nl: "Zones op basis van activiteit" },
    "activityZoneMoveHint": { en: "Drag a zone on the map to adjust its position before adding it.", nl: "Versleep een zone op de kaart om de positie aan te passen voordat je deze toevoegt." },
    "activityZoneFit": { en: "Move this zone fully inside the room and clear of private areas.", nl: "Verplaats deze zone volledig binnen de ruimte en buiten privégebieden." },
    "clearActivity": { en: "Clear activity", nl: "Activiteit wissen" },
    "calibration": { en: "Calibration", nl: "Kalibratie" },
    "calibrationHint": { en: "Calibrate with the room empty. After calibration, the system can also detect people sitting still.", nl: "Kalibreer met een lege ruimte. Daarna kunnen ook stilzittende personen gedetecteerd worden." },
    "calibrateRoom": { en: "Calibrate this room", nl: "Kalibreer deze ruimte" },
    "allRooms": { en: "All rooms", nl: "Alle ruimtes" },
    "trainPosture": { en: "Train posture", nl: "Houding trainen" },
    "trainingPosture": { en: "Posture to record", nl: "Op te nemen houding" },
    "trainHint": { en: "Have one person in this room take the selected posture, then start recording.", nl: "Laat één persoon in deze ruimte de gekozen houding aannemen en start de opname." },
    "record": { en: "Record (15 s)", nl: "Opnemen (15 s)" },
    "clearTraining": { en: "Clear training data", nl: "Trainingsdata wissen" },
    "nodes": { en: "Nodes", nl: "Nodes" },
    "editLayout": { en: "Edit layout", nl: "Indeling bewerken" },
    "flash.dashboard": { en: "Dashboard", nl: "Dashboard" },
    "flash.intro": { en: "Connect an ESP32, ESP32-S3, ESP32-C3 or ESP32-C6 to this computer with a USB data cable.", nl: "Sluit een ESP32, ESP32-S3, ESP32-C3 of ESP32-C6 aan met een USB-datakabel." },
    "flash.browser": { en: "Use desktop Chrome or Edge and open this page over HTTPS or on localhost.", nl: "Gebruik Chrome of Edge op een computer en open deze pagina via HTTPS of op localhost." },
    "flash.settings": { en: "Node settings", nl: "Node-instellingen" },
    "flash.ssid": { en: "Wi-Fi network name", nl: "Wifi-netwerknaam" },
    "flash.password": { en: "Wi-Fi password", nl: "Wifi-wachtwoord" },
    "flash.server": { en: "WiFi Sensing server", nl: "WiFi Sensing-server" },
    "flash.port": { en: "UDP port", nl: "UDP-poort" },
    "flash.serverHint": { en: "Enter the server’s IPv4 address or hostname. Use 255.255.255.255 for local broadcast.", nl: "Voer het IPv4-adres of de hostnaam van de server in. Gebruik 255.255.255.255 voor een lokale broadcast." },
    "flash.advanced": { en: "Advanced options", nl: "Geavanceerde opties" },
    "flash.bssid": { en: "Access point BSSID (optional)", nl: "BSSID van het toegangspunt (optioneel)" },
    "flash.bssidExample": { en: "aa:bb:cc:dd:ee:ff", nl: "aa:bb:cc:dd:ee:ff" },
    "flash.bundle": { en: "Local WiFi Sensing firmware bundle (optional)", nl: "Lokaal WiFi Sensing-firmwarepakket (optioneel)" },
    "flash.bundleHint": { en: "Without a file, the installer uses the firmware bundled with this server release.", nl: "Zonder bestand gebruikt het installatieprogramma de firmware van deze serverrelease." },
    "flash.replace": { en: "Installing replaces the board’s current firmware and WiFi Sensing settings. The password is sent directly to the board over USB.", nl: "De installatie vervangt de firmware en WiFi Sensing-instellingen op de ESP32. Het wachtwoord gaat rechtstreeks via USB naar de ESP32." },
    "flash.install": { en: "Select USB device and install", nl: "Selecteer USB-apparaat en installeer" },
    "flash.pageTitle": { en: "Install ESP32 firmware · WiFi Sensing", nl: "ESP32-firmware installeren · WiFi Sensing" },
    "flash.progress": { en: "Firmware write progress", nl: "Voortgang firmware schrijven" },
    "live": { en: "Live", nl: "Live" },
    "disconnected": { en: "Disconnected", nl: "Verbinding verbroken" },
    "someoneHome": { en: "Someone home", nl: "Iemand thuis" },
    "nobodyHome": { en: "Nobody home", nl: "Niemand thuis" },
    "personCount.one": { en: "{count} person", nl: "{count} persoon" },
    "personCount.other": { en: "{count} people", nl: "{count} personen" },
    "allFloors": { en: "All floors", nl: "Alle verdiepingen" },
    "addFloor": { en: "+ Floor", nl: "+ Verdieping" },
    "privateArea": { en: "Private", nl: "Privé" },
    "simulationPosture": { en: "Sim: {posture}", nl: "Sim: {posture}" },
    "empty": { en: "Empty", nl: "Leeg" },
    "occupied": { en: "Occupied", nl: "Bezet" },
    "noRoomSelected": { en: "No room selected", nl: "Geen ruimte geselecteerd" },
    "personLabel": { en: "Person {id}", nl: "Persoon {id}" },
    "petLabel": { en: "Pet {id}", nl: "Huisdier {id}" },
    "method.heuristic": { en: "heuristic", nl: "heuristiek" },
    "method.trained": { en: "trained model", nl: "getraind model" },
    "confidence": { en: "Confidence {percent}%", nl: "Zekerheid {percent}%" },
    "positionUncertain": { en: "Presence detected, position uncertain", nl: "Aanwezigheid gedetecteerd, positie onzeker" },
    "nobodyDetected": { en: "Nobody detected", nl: "Niemand gedetecteerd" },
    "roomStats": { en: "{floor} · {width} × {depth} m · {nodes} nodes · {links} active links", nl: "{floor} · {width} × {depth} m · {nodes} nodes · {links} actieve links" },
    "people": { en: "People", nl: "Personen" },
    "motion": { en: "Motion", nl: "Beweging" },
    "zonesOccupied": { en: "Zones occupied", nl: "Zones bezet" },
    "calibratingRoom": { en: "Calibrating… {seconds} s left. Stay out of the room.", nl: "Kalibreren… nog {seconds} s. Blijf uit de ruimte." },
    "calibratingAll": { en: "Calibrating all rooms… {seconds} s left. Keep all rooms empty.", nl: "Alle ruimtes kalibreren… nog {seconds} s. Houd alle ruimtes leeg." },
    "calibratedLinks": { en: "{calibrated}/{total} links calibrated", nl: "{calibrated}/{total} links gekalibreerd" },
    "noSamples": { en: "No samples yet", nl: "Nog geen voorbeelden" },
    "recordingPosture": { en: "Recording “{posture}”… {seconds} s left", nl: "Opname ‘{posture}’… nog {seconds} s" },
    "modelTrained": { en: "Model trained", nl: "Model getraind" },
    "heuristicsActive": { en: "Heuristics active", nl: "Heuristiek actief" },
    "removeNode": { en: "Remove {name}", nl: "Verwijder {name}" },
    "nodeLayoutHint": { en: "Drag nodes on the floor plan or change the values in metres. Height z ≈ 0.5 for low nodes and 1.7 for high nodes.", nl: "Sleep nodes op de plattegrond of pas de waarden aan in meters. Hoogte z ≈ 0,5 voor lage nodes en 1,7 voor hoge nodes." },
    "online": { en: "Online", nl: "Online" },
    "offline": { en: "Offline", nl: "Offline" },
    "noNodes": { en: "No nodes in this room yet.", nl: "Nog geen nodes in deze ruimte." },
    "nodePrivacyWarning": { en: "Node {name} is in a private area or near a shared wall. Move it to an interior wall.", nl: "Node {name} staat in privégebied of bij een gedeelde muur. Verplaats de node naar een binnenmuur." },
    "unknownNodes": { en: "Unknown nodes awaiting placement", nl: "Onbekende nodes die nog niet zijn geplaatst" },
    "placeNode": { en: "Place in {room}", nl: "Plaats in {room}" },
    "link": { en: "Link", nl: "Link" },
    "room": { en: "Room", nl: "Ruimte" },
    "rate": { en: "Rate", nl: "Frequentie" },
    "baseline": { en: "Baseline", nl: "Basislijn" },
    "score": { en: "Score", nl: "Score" },
    "auto": { en: "Auto", nl: "Auto" },
    "confirmClearTraining": { en: "Clear all posture training data?", nl: "Alle houdingstrainingsdata wissen?" },
    "requestFailed": { en: "Request failed. {detail}", nl: "Verzoek mislukt. {detail}" },
    "warning.outside": { en: "Node {name} is outside the room ({x}, {y}). Move it into the room.", nl: "Node {name} staat buiten de ruimte ({x}, {y}). Verplaats de node naar de ruimte." },
    "warning.excluded": { en: "Node {name} is near a shared wall or in a private zone. Move it to an interior wall.", nl: "Node {name} staat bij een gedeelde muur of in een privézone. Verplaats de node naar een binnenmuur." },
    "warning.fewNodes": { en: "With fewer than 3 nodes, position and people counts are unreliable.", nl: "Met minder dan 3 nodes zijn positie en personentelling onbetrouwbaar." },
    "emptyFloor": { en: "This floor is empty. Open Layout to draw a room.", nl: "Deze verdieping is leeg. Open Indeling om een ruimte te tekenen." },
    "floorName": { en: "Floor name", nl: "Naam verdieping" },
    "level": { en: "Level", nl: "Niveau" },
    "automatic": { en: "Automatic", nl: "Automatisch" },
    "createFloor": { en: "Create floor", nl: "Verdieping maken" },
    "saveFloor": { en: "Save floor", nl: "Verdieping opslaan" },
    "deleteFloor": { en: "Delete floor", nl: "Verdieping verwijderen" },
    "floorPlan": { en: "Floor plan", nl: "Plattegrond" },
    "floorPlanHint": { en: "Upload a PNG, JPEG or SVG image (max. 10 MB) to trace rooms over. It is only a guide: rooms and boxes still snap to the grid.", nl: "Upload een PNG-, JPEG- of SVG-afbeelding (max. 10 MB) om ruimtes over te tekenen. Het is alleen een hulpmiddel: ruimtes en vakken klikken nog steeds vast op het raster." },
    "uploadFloorPlan": { en: "Upload image", nl: "Afbeelding uploaden" },
    "replaceFloorPlan": { en: "Replace image", nl: "Afbeelding vervangen" },
    "removeFloorPlan": { en: "Remove image", nl: "Afbeelding verwijderen" },
    "confirmRemoveFloorPlan": { en: "Remove the floor plan image and its calibration from {name}?", nl: "De plattegrond en de kalibratie van {name} verwijderen?" },
    "calibrateScale": { en: "Calibrate scale", nl: "Schaal kalibreren" },
    "setPlanOrigin": { en: "Set origin", nl: "Oorsprong instellen" },
    "calibrateFirstPoint": { en: "Click the first point of a known distance on the floor plan.", nl: "Klik op de plattegrond op het eerste punt van een bekende afstand." },
    "calibrateSecondPoint": { en: "Click the second point.", nl: "Klik op het tweede punt." },
    "calibrateEnterDistance": { en: "Enter the real distance between the two points.", nl: "Vul de werkelijke afstand tussen de twee punten in." },
    "calibrateDistance": { en: "Real distance (m)", nl: "Werkelijke afstand (m)" },
    "applyScale": { en: "Apply scale", nl: "Schaal toepassen" },
    "clickPlanOrigin": { en: "Click the point on the floor plan that should be 0, 0 on the grid.", nl: "Klik op het punt van de plattegrond dat 0, 0 op het raster moet worden." },
    "floorPlanOpacity": { en: "Opacity", nl: "Dekking" },
    "floorPlanX": { en: "Position x (m)", nl: "Positie x (m)" },
    "floorPlanY": { en: "Position y (m)", nl: "Positie y (m)" },
    "floorPlanRotation": { en: "Rotation (°)", nl: "Rotatie (°)" },
    "floorPlanScale": { en: "Scale (m per pixel)", nl: "Schaal (m per pixel)" },
    "uploadingFloorPlan": { en: "Uploading floor plan…", nl: "Plattegrond uploaden…" },
    "savingFloorPlan": { en: "Saving floor plan…", nl: "Plattegrond opslaan…" },
    "floorPlanWrongType": { en: "Choose a PNG, JPEG or SVG image.", nl: "Kies een PNG-, JPEG- of SVG-afbeelding." },
    "floorPlanTooLarge": { en: "The image is larger than 10 MB.", nl: "De afbeelding is groter dan 10 MB." },
    "invalidDistance": { en: "Enter a distance greater than 0.", nl: "Vul een afstand groter dan 0 in." },
    "samePoints": { en: "Click two different points.", nl: "Klik op twee verschillende punten." },
    "deleteFloorHint": { en: "Move or remove all rooms on this floor before deleting it.", nl: "Verplaats of verwijder eerst alle ruimtes op deze verdieping." },
    "savingFloor": { en: "Saving floor…", nl: "Verdieping opslaan…" },
    "floorNameRequired": { en: "Enter a floor name.", nl: "Vul een naam voor de verdieping in." },
    "confirmDeleteFloor": { en: "Delete floor “{name}”?", nl: "Verdieping ‘{name}’ verwijderen?" },
    "saving": { en: "Saving…", nl: "Opslaan…" },
    "saveFailed": { en: "Could not save. {detail}", nl: "Opslaan mislukt. {detail}" },
    "editRoom": { en: "Edit room", nl: "Ruimte bewerken" },
    "roomOnFloor": { en: "Room on this floor", nl: "Ruimte op deze verdieping" },
    "newFloorOption": { en: "New floor…", nl: "Nieuwe verdieping…" },
    "newFloor": { en: "New floor", nl: "Nieuwe verdieping" },
    "deleteRoom": { en: "Delete room", nl: "Ruimte verwijderen" },
    "selectZone": { en: "Select a zone", nl: "Kies een zone" },
    "zoneName": { en: "Zone name", nl: "Zonenaam" },
    "deleteZone": { en: "Delete zone", nl: "Zone verwijderen" },
    "wall.top": { en: "Top", nl: "Boven" },
    "wall.bottom": { en: "Bottom", nl: "Onder" },
    "wall.left": { en: "Left", nl: "Links" },
    "wall.right": { en: "Right", nl: "Rechts" },
    "wallMargin": { en: "Shared wall margin (m)", nl: "Marge gedeelde muur (m)" },
    "addPrivateZone": { en: "+ Private zone", nl: "+ Privézone" },
    "selectPrivateZone": { en: "Select a private zone", nl: "Kies een privézone" },
    "privateZoneName": { en: "Private zone name", nl: "Naam privézone" },
    "deletePrivateZone": { en: "Delete private zone", nl: "Privézone verwijderen" },
    "drawRoom": { en: "Draw room", nl: "Teken ruimte" },
    "addBoxTo": { en: "Add box to", nl: "Voeg rechthoek toe aan" },
    "newRoom": { en: "New room", nl: "Nieuwe ruimte" },
    "roomName": { en: "Room name", nl: "Naam ruimte" },
    "saveBox": { en: "Save box", nl: "Rechthoek opslaan" },
    "roomBoxes": { en: "Room boxes", nl: "Rechthoeken van de ruimte" },
    "selectBox": { en: "Select a box", nl: "Kies een rechthoek" },
    "removeBox": { en: "Remove box", nl: "Rechthoek verwijderen" },
    "minimumBoxes": { en: "A room needs at least one box.", nl: "Een ruimte heeft minstens één rechthoek nodig." },
    "dragBox": { en: "Drag on the floor plan to draw a box.", nl: "Sleep op de plattegrond om een rechthoek te tekenen." },
    "selectRoomOnFloor": { en: "Choose a room on this floor.", nl: "Kies een ruimte op deze verdieping." },
    "roomNameRequired": { en: "Enter a room name.", nl: "Vul een naam voor de ruimte in." },
    "roomShapeChanged": { en: "The room shape changed. Select the box again.", nl: "De vorm van de ruimte is gewijzigd. Kies de rechthoek opnieuw." },
    "zoneChanged": { en: "The zone changed. Select it again.", nl: "De zone is gewijzigd. Selecteer de zone opnieuw." },
    "noZoneSuggestions": { en: "No zones from activity yet.", nl: "Nog geen zones op basis van activiteit." },
    "loadingActivity": { en: "Loading activity…", nl: "Activiteit laden…" },
    "added": { en: "Added", nl: "Toegevoegd" },
    "add": { en: "Add", nl: "Toevoegen" },
    "loadRoomActivityFailed": { en: "Could not load activity for {rooms}.", nl: "Activiteit laden mislukt voor {rooms}." },
    "loadActivityFailed": { en: "Could not load activity. {detail}", nl: "Activiteit laden mislukt. {detail}" },
    "drawZone": { en: "Drag inside the selected room to draw a zone.", nl: "Sleep binnen de geselecteerde ruimte om een zone te tekenen." },
    "drawPrivateZone": { en: "Drag inside the selected room to draw a private zone.", nl: "Sleep binnen de geselecteerde ruimte om een privézone te tekenen." },
    "nameAndFloorRequired": { en: "Enter a name and select a floor.", nl: "Vul een naam in en kies een verdieping." },
    "invalidWallMargin": { en: "Enter a margin between 0 and 3 m.", nl: "Vul een marge tussen 0 en 3 m in." },
    "privateZoneNameRequired": { en: "Enter a name for the private zone.", nl: "Vul een naam voor de privézone in." },
    "nameRequired": { en: "Enter a name.", nl: "Vul een naam in." },
    "newFloorNameRequired": { en: "Enter the name of the new floor.", nl: "Vul de naam van de nieuwe verdieping in." },
    "confirmDeleteRoom": { en: "Delete room “{name}”?", nl: "Ruimte ‘{name}’ verwijderen?" },
    "confirmClearActivity": { en: "Clear activity in “{room}”?", nl: "Activiteit in ‘{room}’ wissen?" },
    "clearingActivity": { en: "Clearing activity…", nl: "Activiteit wissen…" },
    "clearActivityFailed": { en: "Could not clear activity. {detail}", nl: "Activiteit wissen mislukt. {detail}" },
    "numberedBox": { en: "Box {number}", nl: "Rechthoek {number}" },
    "flash.invalidSsid": { en: "The Wi-Fi network name must fit in 32 UTF‑8 bytes.", nl: "De wifi-netwerknaam mag maximaal 32 UTF‑8-bytes bevatten." },
    "flash.invalidPassword": { en: "Use a Wi-Fi password of 8–63 UTF‑8 bytes, or leave it empty for an open network.", nl: "Gebruik een wifi-wachtwoord van 8–63 UTF‑8-bytes of laat het leeg voor een open netwerk." },
    "flash.invalidHost": { en: "Enter an IPv4 address or hostname without a URL or port.", nl: "Voer een IPv4-adres of hostnaam in zonder URL of poort." },
    "flash.invalidBssid": { en: "Use the BSSID format aa:bb:cc:dd:ee:ff.", nl: "Gebruik de BSSID-notatie aa:bb:cc:dd:ee:ff." },
    "flash.invalidBundle": { en: "Choose a valid WiFi Sensing firmware bundle.", nl: "Kies een geldig WiFi Sensing-firmwarepakket." },
    "flash.wrongTarget": { en: "The firmware bundle does not match the connected chip.", nl: "Het firmwarepakket past niet bij de aangesloten chip." },
    "flash.invalidFlashData": { en: "The firmware bundle contains invalid flash data.", nl: "Het firmwarepakket bevat ongeldige flashgegevens." },
    "flash.bundleTooLarge": { en: "The firmware bundle is too large.", nl: "Het firmwarepakket is te groot." },
    "flash.bundleUnavailable": { en: "This server could not provide firmware for the chip. Choose a local bundle under Advanced options.", nl: "Deze server kon geen firmware voor de chip leveren. Kies onder Geavanceerde opties een lokaal pakket." },
    "flash.choosePort": { en: "Select the USB serial port for your ESP32.", nl: "Selecteer de USB-seriële poort van je ESP32." },
    "flash.connecting": { en: "Connecting to the ESP32…", nl: "Verbinding maken met de ESP32…" },
    "flash.unsupportedChip": { en: "Chip {chip} is unsupported.", nl: "Chip {chip} wordt niet ondersteund." },
    "flash.loading": { en: "Loading firmware for {chip}…", nl: "Firmware voor {chip} laden…" },
    "flash.writing": { en: "Writing and verifying firmware for {chip}. Keep USB connected.", nl: "Firmware voor {chip} schrijven en controleren. Laat de USB-kabel aangesloten." },
    "flash.verified": { en: "Firmware verified. Check the dashboard for the node once it joins Wi-Fi.", nl: "Firmware gecontroleerd. Kijk op het dashboard zodra de node met wifi is verbonden." },
    "flash.reset": { en: "Firmware verified. Reset or power-cycle the ESP32 to start it.", nl: "Firmware gecontroleerd. Reset de ESP32 of onderbreek kort de voeding om hem te starten." },
    "flash.noPort": { en: "No USB serial port selected.", nl: "Geen USB-seriële poort geselecteerd." },
    "flash.writeFailed": { en: "Flashing failed. Reconnect the USB cable and retry.", nl: "Flashen mislukt. Sluit de USB-kabel opnieuw aan en probeer het opnieuw." },
    "flash.connectFailed": { en: "Could not connect. Close other serial apps. If needed, hold BOOT, tap EN/RESET, release BOOT and retry.", nl: "Kan geen verbinding maken. Sluit andere seriële apps. Houd zo nodig BOOT ingedrukt, druk kort op EN/RESET, laat BOOT los en probeer opnieuw." },
    "flash.insecure": { en: "USB flashing requires HTTPS or localhost. Open the dashboard on one of those addresses.", nl: "Voor flashen via USB is HTTPS of localhost vereist. Open het dashboard op een van die adressen." },
    "flash.noSerial": { en: "Web Serial is unavailable. Use desktop Chrome or Edge.", nl: "Web Serial is niet beschikbaar. Gebruik Chrome of Edge op een computer." },
    "flash.bundleReadFailed": { en: "Could not read the firmware bundle.", nl: "Kan het firmwarepakket niet lezen." },
    "flash.settingsFailed": { en: "Could not read the node settings.", nl: "Kan de node-instellingen niet lezen." },
    "mapLayers": { en: "Map layers", nl: "Kaartlagen" },
    "privacyZones": { en: "Privacy zones", nl: "Privézones" },
    "zones": { en: "Zones", nl: "Zones" },
    "zoomIn": { en: "Zoom in", nl: "Inzoomen" },
    "zoomOut": { en: "Zoom out", nl: "Uitzoomen" },
    "fitFloor": { en: "Fit floor", nl: "Hele verdieping tonen" },
    "close": { en: "Close", nl: "Sluiten" },
    "body.adult": { en: "adult", nl: "volwassene" },
    "body.child": { en: "child", nl: "kind" },
    "body.pet": { en: "pet", nl: "huisdier" },
    "perMinute": { en: "{value} /min", nl: "{value} /min" },
    "breathing": { en: "Breathing", nl: "Ademhaling" },
    "breathingConfidence": { en: "Breathing estimate confidence {percent}%", nl: "Zekerheid ademhalingsschatting {percent}%" },
    "breathingHint": { en: "Breathing is estimated only for people who are still. It is an estimate from WiFi signals, not a medical device.", nl: "De ademhaling wordt alleen geschat voor mensen die stil zijn. Het is een schatting op basis van wifisignalen, geen medisch hulpmiddel." },
    "heartRate": { en: "Heart rate (radar)", nl: "Hartslag (radar)" },
    "fallStatus": { en: "Fall", nl: "Val" },
    "possibleFall": { en: "Possible fall", nl: "Mogelijke val" },
    "fallChecking": { en: "Checking a possible fall", nl: "Mogelijke val wordt gecontroleerd" },
    "noFall": { en: "None detected", nl: "Niets gedetecteerd" },
    "sleep": { en: "Sleep", nl: "Slaap" },
    "sinceTime": { en: "since {time}", nl: "sinds {time}" },
    "restlessness": { en: "Restlessness", nl: "Onrust" },
    "outOfBedTonight": { en: "Out of bed tonight", nl: "Uit bed vannacht" },
    "timesCount": { en: "{count}×", nl: "{count}×" },
    "sleepHint": { en: "Sleep data are assistive estimates from WiFi signals, not a medical device.", nl: "Slaapgegevens zijn ondersteunende schattingen op basis van wifisignalen, geen medisch hulpmiddel." },
    "fallAlertTitle": { en: "Possible fall in {room}", nl: "Mogelijke val in {room}" },
    "fallAlertTime": { en: "Seen at {time}", nl: "Gezien om {time}" },
    "showOnMap": { en: "Show on map", nl: "Toon op kaart" },
    "resetFall": { en: "Reset", nl: "Resetten" },
    "resettingFall": { en: "Resetting…", nl: "Resetten…" },
    "fallHint": { en: "Fall detection is an assistive estimate from WiFi signals, not a certified alarm or medical device. Check on the person.", nl: "Valdetectie is een ondersteunende schatting op basis van wifisignalen, geen gecertificeerd alarm of medisch hulpmiddel. Ga bij de persoon kijken." },
    "allowLying": { en: "Lying here is normal (couch)", nl: "Liggen is hier normaal (bank)" },
    "bedZone": { en: "Bed (sleep monitoring)", nl: "Bed (slaapmonitoring)" },
    "zoneFlagsHint": { en: "Lying down in these zones never counts as a fall. Bed zones also get sleep estimates (assistive, not a medical device).", nl: "Liggen in deze zones telt nooit als val. Bedzones krijgen ook slaapschattingen (ondersteunend, geen medisch hulpmiddel)." },
    "bedUnsupported": { en: "Lying down in a couch zone never counts as a fall. Bed zones need sleep monitoring, which this server does not offer yet.", nl: "Liggen in een bankzone telt nooit als val. Bedzones vereisen slaapmonitoring, die deze server nog niet biedt." },
    "sleepUnknown": { en: "No sleep data yet", nl: "Nog geen slaapgegevens" },
    "inBed": { en: "In bed", nl: "In bed" },
    "inBedSince": { en: "In bed since {time}", nl: "In bed sinds {time}" },
    "notInBed": { en: "Not in bed", nl: "Niet in bed" },
    "outOfBedCount": { en: "out of bed {count}× tonight", nl: "{count}× uit bed vannacht" },
    "estimateHint": { en: "Estimates from WiFi signals. Not a medical device or certified alarm.", nl: "Schattingen op basis van wifisignalen. Geen medisch hulpmiddel of gecertificeerd alarm." },
    "roomIcon": { en: "Icon", nl: "Pictogram" },
    "icon.auto": { en: "Automatic (from name)", nl: "Automatisch (op naam)" },
    "icon.living": { en: "Living room", nl: "Woonkamer" },
    "icon.kitchen": { en: "Kitchen", nl: "Keuken" },
    "icon.bed": { en: "Bedroom", nl: "Slaapkamer" },
    "icon.bath": { en: "Bathroom", nl: "Badkamer" },
    "icon.office": { en: "Office", nl: "Kantoor" },
    "icon.other": { en: "Other", nl: "Overig" },
    "suggestion.walking": { en: "Walkway", nl: "Looproute" },
    "suggestion.standing": { en: "Standing area", nl: "Staplek" },
    "suggestion.sitting": { en: "Seating area", nl: "Zitplek" },
    "suggestion.lying": { en: "Lying area", nl: "Ligplek" },
  };

  let language = navigator.language?.toLowerCase().startsWith("nl") ? "nl" : "en";
  try {
    const saved = localStorage.getItem("language")?.toLowerCase().split("-")[0];
    if (saved === "en" || saved === "nl") language = saved;
  } catch { /* Storage can be disabled. */ }

  function t(key, values) {
    const message = Object.hasOwn(messages, key) ? messages[key][language] : key;
    return values ? message.replace(/\{(\w+)\}/g, (_, name) => values[name] ?? "") : message;
  }

  function translate(root = document) {
    for (const element of root.querySelectorAll("[data-i18n]")) {
      const { i18n, i18nNumber } = element.dataset;
      const label = t(i18n, i18nNumber === undefined ? undefined : { number: i18nNumber });
      if (element.textContent !== label) element.textContent = label;
    }
    for (const attr of ["aria-label", "placeholder"]) {
      const source = `data-i18n-${attr}`;
      for (const element of root.querySelectorAll(`[${source}]`)) {
        element.setAttribute(attr, t(element.getAttribute(source)));
      }
    }
  }

  function init(onChange) {
    const switcher = document.getElementById("language");
    function update() {
      document.documentElement.lang = language;
      translate();
      switcher.value = language;
    }
    update();
    switcher.hidden = false;
    switcher.addEventListener("change", () => {
      language = switcher.value;
      try { localStorage.setItem("language", language); } catch { /* Storage can be disabled. */ }
      update();
      onChange();
    });
  }

  // The room API still sends free-text warnings and posture methods.
  function roomWarning(warning) {
    const outside = /^Node (.+) staat buiten de ruimte \(([^,]+), ([^)]+)\); verplaats hem\.$/.exec(warning);
    if (outside) {
      const [, name, x, y] = outside;
      return t("warning.outside", { name, x, y });
    }
    const excluded = /^Node (.+) staat op\/naast een gedeelde muur of in een privézone; verplaats hem naar een binnenmuur\.$/.exec(warning);
    if (excluded) return t("warning.excluded", { name: excluded[1] });
    if (warning === "Minder dan 3 nodes: positie en aantal personen zijn dan onbetrouwbaar.") return t("warning.fewNodes");
    return warning;
  }

  function postureMethod(method) {
    if (method === "heuristiek" || method === "heuristic") return t("method.heuristic");
    if (method === "getraind" || method === "trained") return t("method.trained");
    return method;
  }

  function suggestionLabel(name, posture) {
    const key = `suggestion.${posture}`;
    const labels = messages[key];
    return labels && Object.values(labels).includes(name) ? t(key) : name;
  }

  const locale = () => language === "nl" ? "nl-NL" : "en-GB";

  return { init, t, translate, locale, roomWarning, postureMethod, suggestionLabel };
})();

globalThis.I18n = I18n;
